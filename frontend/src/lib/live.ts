/**
 * The live data of every page, through one shared cache and one request.
 *
 * Pages ask for spectra, rates and traces as before (getHistogram, getPsd…),
 * but the requests made at the same moment go to the server together as one
 * POST /live (server/app/routes/live.py), and each carries the fingerprint of
 * what this browser already holds. When nothing changed, the server sends
 * back only the fingerprint and the cached copy is used: a stopped run, or a
 * page showing the same spectra, costs almost nothing.
 *
 * - Shared: two parts of the page asking for the same thing at once make one
 *   item, and an answer in flight is shared.
 * - Kept: the cache outlives the page, so going back to one is instant on
 *   the next answer, and asks only for what changed.
 * - Paused: requests marked `pausable` wait while the tab is hidden, and go
 *   out together when it is shown again.
 *
 * Each caller gets its own copy of the data, free to change.
 */

export type LiveParams = Record<string, string | number | boolean | null | undefined>

export type LiveOptions = {
  /** Wait while the browser tab is hidden (spectra, traces). */
  pausable?: boolean
  /** Use a cached answer younger than this without asking (ms). */
  maxAgeMs?: number
}

export type LiveResult<T = unknown> = {
  data: T
  /** False when the server said the data are the same as last time. */
  changed: boolean
}

export type LiveItem = { path: string; params?: Record<string, string>; have?: string }
export type LiveAnswer =
  | { v: string; same: true }
  | { v?: string; status: number; data: unknown }
export type Transport = (items: LiveItem[]) => Promise<LiveAnswer[]>

/** An error shaped as the API client's, so callers read error.response.status as before. */
export class LiveError extends Error {
  response: { status: number; data: unknown }
  constructor(path: string, status: number, data: unknown) {
    super(`${path}: ${status}`)
    this.response = { status, data }
  }
}

type Waiter = { resolve: (r: LiveResult) => void; reject: (e: unknown) => void }
type Pending = { item: LiveItem; waiters: Waiter[]; pausable: boolean }
type Entry = { v: string; data: unknown; at: number }

const MAX_ITEMS = 256
const BATCH_MS = 40
const MAX_ENTRIES = 600

const clone = <T,>(x: T): T => (x === null || typeof x !== 'object' ? x : structuredClone(x))

export function liveKey(path: string, params?: LiveParams): string {
  const parts = Object.entries(params ?? {})
    .filter(([, v]) => v !== undefined && v !== null)
    .map(([k, v]) => `${k}=${String(v)}`)
    .sort()
  return parts.length ? `${path}?${parts.join('&')}` : path
}

export class LiveCache {
  private entries = new Map<string, Entry>()
  private pending = new Map<string, Pending>()
  private inflight = new Map<string, Waiter[]>()
  private timer: ReturnType<typeof setTimeout> | null = null
  private waitingForShow = false

  constructor(private transport: Transport,
              private hidden: () => boolean = () => typeof document !== 'undefined' && document.hidden,
              private now: () => number = () => Date.now()) {}

  get<T = unknown>(path: string, params?: LiveParams, opts: LiveOptions = {}): Promise<LiveResult<T>> {
    const key = liveKey(path, params)
    const cached = this.entries.get(key)
    if (cached && opts.maxAgeMs && this.now() - cached.at < opts.maxAgeMs) {
      return Promise.resolve({ data: clone(cached.data) as T, changed: false })
    }
    return new Promise<LiveResult<T>>((resolve, reject) => {
      const waiter = { resolve: resolve as Waiter['resolve'], reject }
      const flying = this.inflight.get(key)
      if (flying) { flying.push(waiter); return }
      const queued = this.pending.get(key)
      if (queued) {
        queued.waiters.push(waiter)
        queued.pausable &&= !!opts.pausable
        return
      }
      const strParams: Record<string, string> = {}
      for (const [k, v] of Object.entries(params ?? {})) if (v !== undefined && v !== null) strParams[k] = String(v)
      this.pending.set(key, { item: { path, params: strParams }, waiters: [waiter], pausable: !!opts.pausable })
      this.schedule()
    })
  }

  /** What is held for this request, without asking (a copy), or undefined. */
  peek<T = unknown>(path: string, params?: LiveParams): T | undefined {
    const e = this.entries.get(liveKey(path, params))
    return e ? (clone(e.data) as T) : undefined
  }

  private schedule() {
    if (this.timer !== null) return
    // Requests of the next few milliseconds join the same POST: the parts
    // of a page poll on timers of their own, rarely in the same instant.
    this.timer = setTimeout(() => { this.timer = null; void this.flush() }, BATCH_MS)
  }

  private whenShown() {
    if (this.waitingForShow || typeof document === 'undefined') return
    this.waitingForShow = true
    const onShow = () => {
      if (this.hidden()) return
      document.removeEventListener('visibilitychange', onShow)
      this.waitingForShow = false
      this.schedule()
    }
    document.addEventListener('visibilitychange', onShow)
  }

  async flush(): Promise<void> {
    const hidden = this.hidden()
    const batch: [string, Pending][] = []
    for (const [key, p] of Array.from(this.pending.entries())) {
      if (hidden && p.pausable) continue
      batch.push([key, p])
      if (batch.length === MAX_ITEMS) break
    }
    if (hidden && batch.length < this.pending.size) this.whenShown()
    if (!batch.length) return
    for (const [key, p] of batch) { this.pending.delete(key); this.inflight.set(key, p.waiters) }
    if (this.pending.size && !(hidden && Array.from(this.pending.values()).every((p) => p.pausable))) this.schedule()

    const items = batch.map(([key, p]) => {
      const have = this.entries.get(key)?.v
      return have ? { ...p.item, have } : p.item
    })
    let answers: LiveAnswer[]
    try {
      answers = await this.transport(items)
    } catch (e) {
      for (const [key] of batch) {
        const waiters = this.inflight.get(key) ?? []
        this.inflight.delete(key)
        waiters.forEach((w) => w.reject(e))
      }
      return
    }
    batch.forEach(([key, p], i) => {
      const waiters = this.inflight.get(key) ?? []
      this.inflight.delete(key)
      const a = answers[i]
      const entry = this.entries.get(key)
      if (a && 'same' in a && a.same && entry) {
        entry.at = this.now()
        waiters.forEach((w) => w.resolve({ data: clone(entry.data), changed: false }))
        return
      }
      if (!a || 'same' in a) {
        // "Same" for something no longer held (dropped from the cache meanwhile): ask again.
        this.entries.delete(key)
        waiters.forEach((w) => this.get(p.item.path, p.item.params).then(w.resolve, w.reject))
        return
      }
      if (a.status >= 200 && a.status < 300) {
        if (a.v) this.remember(key, { v: a.v, data: a.data, at: this.now() })
        waiters.forEach((w) => w.resolve({ data: clone(a.data), changed: true }))
      } else {
        this.entries.delete(key)
        waiters.forEach((w) => w.reject(new LiveError(p.item.path, a.status, a.data)))
      }
    })
  }

  private remember(key: string, entry: Entry) {
    this.entries.delete(key)
    this.entries.set(key, entry)
    while (this.entries.size > MAX_ENTRIES) {
      const oldest = this.entries.keys().next().value
      if (oldest === undefined) break
      this.entries.delete(oldest)
    }
  }

  /** Forget what is held (another server answers now). */
  clear() { this.entries.clear() }

  get size() { return this.entries.size }
}
