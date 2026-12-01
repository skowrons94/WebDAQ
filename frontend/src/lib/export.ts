// Getting data out: exports of chosen runs and deposits in a repository
// (server/app/services/dataset.py, exports.py, deposits.py). The types the
// server answers with, and the logic of the dialogs that needs no page.

// ── Exports ──────────────────────────────────────────────────────────────────

/** Which runs: these numbers, the ones a filter matches, or all of them. */
export type ExportSelection =
  | { runs: number[] }
  | { filter: { from?: string | null; to?: string | null; run_types?: string[]; flags?: string[] } }
  | { all: true }

export interface ExportContent {
  key: string
  label: string
  description: string
  default: boolean
}

export interface ExportOptions {
  contents: ExportContent[]
  formats: { key: ExportFormat; label: string }[]
  /** Where exports are written on the acquisition computer. */
  folder: string
  /** Other folders the installation allows (names; for administrators of the experiment). */
  locations: string[]
  keep_days: number
  reserve_bytes: number
  browser_download_max: number
}

export type ExportFormat = 'zip' | 'split' | 'directory'

export interface ExportEstimate {
  runs: number[]
  n_runs: number
  skipped: { run_number: number; reason: string }[]
  description: string
  by_content: Record<string, { files: number; bytes: number }>
  left_out: number
  log_entries: number
  total_bytes: number
  total_files: number
  free_bytes: number | null
  needed_bytes: number
  reserve_bytes: number
  fits: boolean
}

export type ExportStatus = 'waiting' | 'building' | 'done' | 'failed' | 'cancelled' | 'interrupted'

export interface ExportJob {
  id: string
  name: string
  status: ExportStatus
  created: string
  started: string | null
  finished: string | null
  by: string | null
  description: string
  runs: number[]
  contents: string[]
  format: ExportFormat
  location: string | null
  /** Where it is on the acquisition computer. */
  directory: string
  total_bytes: number
  done_bytes: number
  total_files: number
  done_files: number
  current: string | null
  outputs: { name: string; bytes: number }[]
  bytes: number | null
  error: string | null
  expires?: string | null
  verified: { at: string; ok: boolean; problems: string[]; files_checked: number; bytes_checked: number } | null
  verifying?: { started: string; done_bytes: number; total_bytes: number } | null
  citation?: string | null
  active: boolean
  downloadable: boolean
  browser_download: boolean
}

export function formatSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${Math.round(bytes)} B`
  const units = ['kB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1 }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`
}

/** Run numbers as a person writes them: 41–43, 50. */
export function runListText(runs: number[], most = 8): string {
  const sorted = Array.from(new Set(runs)).sort((a, b) => a - b)
  const pieces: string[] = []
  for (let i = 0; i < sorted.length; i += 1) {
    let j = i
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j += 1
    pieces.push(j > i + 1 ? `${sorted[i]}–${sorted[j]}` : j > i ? `${sorted[i]}, ${sorted[j]}` : `${sorted[i]}`)
    i = j
  }
  if (pieces.length > most) return `${pieces.slice(0, most).join(', ')}, … (${sorted.length} runs)`
  return pieces.join(', ')
}

export function runCount(count: number): string {
  return `${count} ${count === 1 ? 'run' : 'runs'}`
}

/** What the dialog starts with ticked. */
export function defaultContents(contents: ExportContent[]): string[] {
  return contents.filter((c) => c.default).map((c) => c.key)
}

/** The size of what is ticked, from one estimate of everything: ticking a box needs no request. */
export function chosenBytes(estimate: Pick<ExportEstimate, 'by_content'> | null, chosen: string[]): number {
  if (!estimate) return 0
  return chosen.reduce((sum, key) => sum + (estimate.by_content[key]?.bytes ?? 0), 0)
}

export function chosenFiles(estimate: Pick<ExportEstimate, 'by_content'> | null, chosen: string[]): number {
  if (!estimate) return 0
  return chosen.reduce((sum, key) => sum + (estimate.by_content[key]?.files ?? 0), 0)
}

/** Whether that much fits on the disk, leaving the room data taking is kept. */
export function fitsOnDisk(bytes: number, estimate: Pick<ExportEstimate, 'free_bytes' | 'reserve_bytes'> | null): boolean {
  if (!estimate || estimate.free_bytes === null) return true
  return bytes + estimate.reserve_bytes <= estimate.free_bytes
}

/** Why the export cannot be started as the dialog stands; '' when it can. */
export function exportProblem(estimate: ExportEstimate | null, chosen: string[]): string {
  if (!estimate) return 'Working out the size…'
  if (chosen.length === 0) return 'Choose at least one thing to put in.'
  if (estimate.n_runs === 0) return 'No run to export.'
  const bytes = chosenBytes(estimate, chosen)
  if (!fitsOnDisk(bytes, estimate)) {
    return `Not enough room on the disk: ${formatSize(bytes)} to write, ${formatSize(estimate.free_bytes)} free, `
      + `and ${formatSize(estimate.reserve_bytes)} are kept free for data taking.`
  }
  return ''
}

export interface RunFilter { from: string; to: string; runTypes: string[]; flags: string[] }
export const NO_RUN_FILTER: RunFilter = { from: '', to: '', runTypes: [], flags: [] }

/** The filter of the dialog as the server reads it; a sentence when it cannot be one. */
export function filterSelection(filter: RunFilter): ExportSelection | string {
  if (filter.from && filter.to && filter.from > filter.to) return 'The range ends before it starts.'
  if (!filter.from && !filter.to && filter.runTypes.length === 0 && filter.flags.length === 0) return { all: true }
  return { filter: { from: filter.from || null, to: filter.to || null, run_types: filter.runTypes, flags: filter.flags } }
}

export function percent(done: number | null | undefined, total: number | null | undefined): number {
  if (!total || !done || total <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((done / total) * 100)))
}

const EXPORT_STATES: Record<ExportStatus, string> = {
  waiting: 'Waiting for another export',
  building: 'Being written',
  done: 'Ready',
  failed: 'Failed',
  cancelled: 'Stopped',
  interrupted: 'Interrupted',
}

export function exportStateLabel(job: Pick<ExportJob, 'status' | 'verifying'>): string {
  if (job.status === 'done' && job.verifying) return 'Being checked'
  return EXPORT_STATES[job.status] ?? job.status
}

/** What a finished export is, in a few words: "3 zip files, 1.2 GB". */
export function exportOutputText(job: Pick<ExportJob, 'outputs' | 'format' | 'bytes'>): string {
  if (!job.outputs.length) return ''
  const what = job.format === 'directory' ? 'a directory'
    : job.outputs.length === 1 ? 'one zip file' : `${job.outputs.length} zip files`
  return `${what}, ${formatSize(job.bytes)}`
}

/** How a script fetches an export too large for the browser. */
export function downloadCommand(base: string, job: Pick<ExportJob, 'id' | 'outputs'>, part?: string): string {
  const name = part ?? job.outputs[0]?.name ?? 'dataset.zip'
  const query = job.outputs.length > 1 ? `?part=${encodeURIComponent(name)}` : ''
  return `curl -C - -H "Authorization: Bearer $WEBDAQ_TOKEN" -o "${name}" "${base}/exports/${job.id}/download${query}"`
}

// ── Deposits ─────────────────────────────────────────────────────────────────

export interface Creator { name: string; orcid?: string; affiliation?: string; ror?: string }

export interface DepositForm {
  title: string
  description: string
  creators: Creator[]
  keywords: string[]
  license: string
  funding: string[]
  publication_date: string
  version: string
  publisher: string
  related: { identifier: string; relation: string }[]
  collected_from: string
  collected_to: string
}

export interface RepositorySettings {
  kind: string
  base_url: string
  community: string
  default_license: string
  /** A repository for trying out: its DOIs are not real. */
  test: boolean
  test_by_address: boolean
  has_token: boolean
  token_hint: string
  sandbox: string
  production: string
  licenses: { id: string; name: string; url: string; summary: string }[]
}

export interface DepositPrefill {
  form: DepositForm
  runs: number[]
  description: string
  total_bytes: number
  warnings: string[]
  repository: { base_url: string; test: boolean; community: string; has_token: boolean }
  relations: Record<string, string>
  licenses: { id: string; name: string; url: string; summary: string }[]
  version_of: { id: string; doi: string | null; title: string | null } | null
  free_bytes: number | null
  fits: boolean
}

export type DepositStatus =
  'building' | 'uploading' | 'draft' | 'interrupted' | 'failed' | 'submitted' | 'published' | 'discarded'

export interface Deposit {
  id: string
  created: string
  by: string | null
  base_url: string
  test: boolean
  community: string
  record_id: string
  doi: string | null
  html_url: string | null
  status: DepositStatus
  error: string | null
  title: string
  runs: number[]
  description: string
  version_of: string | null
  files: { name: string; bytes: number; status: 'waiting' | 'sending' | 'done'; sent?: number }[]
  published_at: string | null
  citation: string | null
  total_bytes: number
  done_bytes: number
  working: boolean
  build?: { done_bytes: number; total_bytes: number; status: string }
  contents: string[]
  selection: ExportSelection
}

/** A deposit a run is in, as its page is told. */
export interface RunDeposit {
  id: string
  status: DepositStatus
  doi: string | null
  html_url: string | null
  title: string
  test: boolean
  created: string
  published_at: string | null
  base_url: string
  citation: string | null
}

const DEPOSIT_STATES: Record<DepositStatus, string> = {
  building: 'Writing the dataset',
  uploading: 'Sending the files',
  draft: 'Draft, not public',
  interrupted: 'Stopped before the end',
  failed: 'Failed',
  submitted: 'With the community\'s curators',
  published: 'Published',
  discarded: 'Discarded',
}

export function depositStateLabel(status: DepositStatus): string {
  return DEPOSIT_STATES[status] ?? status
}

/** How far a deposit is, 0–100: the dataset first, then the files. */
export function depositPercent(deposit: Pick<Deposit, 'status' | 'done_bytes' | 'total_bytes' | 'build'>): number {
  if (deposit.status === 'building') return percent(deposit.build?.done_bytes, deposit.build?.total_bytes)
  if (deposit.status === 'draft' || deposit.status === 'published' || deposit.status === 'submitted') return 100
  return percent(deposit.done_bytes, deposit.total_bytes)
}

export interface DepositActions {
  stop: boolean; resume: boolean; refresh: boolean; publish: boolean
  discard: boolean; remove: boolean; newVersion: boolean
}

/** What can be done with a deposit as it stands. Everything here is an administrator's. */
export function depositActions(deposit: Pick<Deposit, 'status' | 'test'>, isAdmin: boolean): DepositActions {
  const none = { stop: false, resume: false, refresh: false, publish: false, discard: false, remove: false, newVersion: false }
  if (!isAdmin) return none
  const s = deposit.status
  return {
    stop: s === 'building' || s === 'uploading',
    resume: s === 'interrupted' || s === 'failed',
    refresh: s === 'draft' || s === 'submitted',
    publish: s === 'draft',
    discard: s === 'draft' || s === 'interrupted' || s === 'failed',
    // A record with a real DOI stays on the list: it says where the runs' DOI came from.
    remove: s === 'discarded' || (s === 'published' && deposit.test),
    newVersion: s === 'published',
  }
}

/** The last character of an ORCID iD, from the fifteen digits before it (ISO 7064, 11-2). */
function orcidCheck(digits: string): string {
  let total = 0
  for (const d of digits) total = (total + Number(d)) * 2
  const result = (12 - (total % 11)) % 11
  return result === 10 ? 'X' : String(result)
}

/** Why a text is not an ORCID iD; '' when it is one, or empty. */
export function orcidProblem(text: string): string {
  const value = text.trim().replace(/^https?:\/\/(www\.)?orcid\.org\//i, '').toUpperCase()
  if (!value) return ''
  if (!/^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$/.test(value)) return 'An ORCID iD is sixteen digits in four groups, like 0000-0002-1825-0097.'
  const digits = value.replace(/-/g, '')
  if (orcidCheck(digits.slice(0, 15)) !== digits[15]) return 'One digit of this ORCID iD is mistyped (its check digit does not match).'
  return ''
}

const DAY = /^\d{4}-\d{2}-\d{2}$/

/** What has to be put right before a draft can be made; empty when nothing. */
export function depositFormProblems(form: DepositForm): string[] {
  const problems: string[] = []
  if (form.title.trim().length < 3) problems.push('Give the deposit a title.')
  const named = form.creators.filter((c) => c.name.trim())
  if (named.length === 0) problems.push('Name at least one creator.')
  for (const creator of form.creators) {
    if (!creator.name.trim() && (creator.orcid?.trim() || creator.affiliation?.trim())) {
      problems.push('A creator has an ORCID iD or an affiliation but no name.')
    }
    const wrong = orcidProblem(creator.orcid ?? '')
    if (wrong) problems.push(`${creator.name.trim() || 'A creator'}: ${wrong}`)
  }
  if (!DAY.test(form.publication_date)) problems.push('Give the publication date.')
  if (form.collected_from && form.collected_to && form.collected_from > form.collected_to) {
    problems.push('The data taking ends before it starts.')
  }
  for (const item of form.related) {
    const id = item.identifier.trim()
    if (id && !/^(https?:\/\/\S+|10\.\d{4,9}\/\S+|doi:\s*10\.\S+|urn:\S+|arxiv:\S+)$/i.test(id)) {
      problems.push(`"${id}" is not a DOI or a web address.`)
    }
  }
  return problems
}

/** The form as it is sent: empty rows dropped, texts trimmed. */
export function cleanDepositForm(form: DepositForm): DepositForm {
  return {
    ...form,
    title: form.title.trim(),
    description: form.description.trim(),
    creators: form.creators.filter((c) => c.name.trim()).map((c) => {
      const creator: Creator = { name: c.name.trim() }
      if (c.orcid?.trim()) creator.orcid = c.orcid.trim()
      if (c.affiliation?.trim()) creator.affiliation = c.affiliation.trim()
      if (c.ror?.trim() && creator.affiliation) creator.ror = c.ror.trim()
      return creator
    }),
    keywords: form.keywords.map((k) => k.trim()).filter(Boolean),
    funding: form.funding.map((f) => f.trim()).filter(Boolean),
    related: form.related.filter((r) => r.identifier.trim()).map((r) => ({ identifier: r.identifier.trim(), relation: r.relation })),
    version: form.version.trim(),
    publisher: form.publisher.trim(),
  }
}

export type RepositoryChoice = 'sandbox' | 'production' | 'other'

/** Which of the three the address is: Zenodo's sandbox, Zenodo, or another repository. */
export function repositoryChoice(settings: Pick<RepositorySettings, 'base_url' | 'sandbox' | 'production'>): RepositoryChoice {
  if (settings.base_url === settings.sandbox) return 'sandbox'
  if (settings.base_url === settings.production) return 'production'
  return 'other'
}

/** The name of a repository for a sentence: its host. */
export function repositoryName(baseUrl: string): string {
  try {
    const host = new URL(baseUrl).host
    if (host === 'zenodo.org') return 'Zenodo'
    if (host === 'sandbox.zenodo.org') return 'the Zenodo sandbox'
    return host
  } catch {
    return baseUrl
  }
}

/** What "Publish" must make clear before it is pressed. */
export function publishWarning(deposit: Pick<Deposit, 'test' | 'base_url' | 'community' | 'runs'>): string[] {
  const where = repositoryName(deposit.base_url)
  const lines = [
    `The record and its files become public on ${where} and stay there: a published record cannot be removed, and its files cannot be changed. This cannot be undone.`,
    `Its DOI is then written to ${runCount(deposit.runs.length)} here: into each run's record, its metadata.json and its RO-Crate.`,
  ]
  if (deposit.community) lines.unshift(`The record goes to the curators of the community "${deposit.community}" first, and is published when they accept it.`)
  if (deposit.test) lines.push('This is a repository for trying out: the DOI it gives is not a real one. Take the deposit off the list afterwards to remove it from the runs again.')
  return lines
}
