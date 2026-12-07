"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import {
  ChevronDown, ChevronUp, Download, Filter, Loader2, NotebookPen, Plus, RefreshCw, Search,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { EmptyState, ErrorState } from "@/components/ui/empty-state"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useToast } from "@/components/ui/use-toast"
import {
  exportLogbook, getElogSettings, getLogbookFacets, getLogbookTimeline, getLogbookTypes,
  getOpenLogEntries,
} from "@/lib/api"
import {
  LOGBOOK_CHANGED, NO_LOGBOOK_FILTERS, activeFilterCount, appendOlder, dayHeading, entryAuthor,
  entryTitle, exportScope, filterProblem, filtersToQuery, groupByDay, itemKey, localDateTime, refreshNewest, serverMessage,
  type LogEntry, type LogbookFilters, type TimelineItem,
} from "@/lib/logbook"
import { RUNS_CHANGED } from "@/components/recent-runs"
import { useAccount } from "@/hooks/use-account"
import { useRunStatus } from "@/hooks/use-run-status"
import { useSite } from "@/store/site-store"
import { cn } from "@/lib/utils"
import { EntryCard, OpenBadge } from "./entry-card"
import { EntryComposer } from "./entry-composer"
import { RunEvent } from "./run-event"
import { TypeBadge } from "./type-badge"

const SELECT = "flex h-9 w-full rounded-md border border-input bg-background px-2 text-sm pointer-coarse:min-h-11"
const PAGE = 50
const KEPT_FILTERS = "logbook-timeline-filters"

/** The filters this tab last used, or none (storage may be unavailable). */
function keptFilters(): LogbookFilters {
  try {
    const saved = JSON.parse(sessionStorage.getItem(KEPT_FILTERS) ?? "null")
    if (saved && typeof saved === "object") {
      const merged = { ...NO_LOGBOOK_FILTERS, ...saved }
      if (Array.isArray(merged.types) && ["all", "entries", "runs"].includes(merged.show)) return merged
    }
  } catch { /* none */ }
  return NO_LOGBOOK_FILTERS
}

/** The experiment's entry types and attachment limit, shared by every composer on the page. */
export function useLogbookTypes() {
  const { data } = useQuery({ queryKey: ["logbook-types"], queryFn: getLogbookTypes, staleTime: 60_000 })
  return data
}

/** Whether the ELOG module is on and the server is configured for posting. */
export function useElogOn(): boolean {
  const site = useSite()
  const on = site.has("elog")
  const { data } = useQuery({ queryKey: ["elog-settings-enabled"], queryFn: getElogSettings, enabled: on, staleTime: 60_000 })
  return on && !!data?.enabled && !!data?.url
}

/**
 * The logbook as one story, newest first: what people wrote, and each run's
 * start and stop with its notes. Writing an entry is at the top; what is
 * still open (problems, to-dos) is listed before the days.
 */
export function LogbookTimeline() {
  const { toast } = useToast()
  const { canOperate } = useAccount()
  const settings = useLogbookTypes()
  const elogOn = useElogOn()
  const isRunning = useRunStatus((s) => s.isRunning)
  const runNumber = useRunStatus((s) => s.runNumber)
  const saving = useRunStatus((s) => s.saving)
  // An unsaved run has no record an entry could refer to.
  const currentRun = isRunning && saving !== false ? runNumber : null

  // The filters survive a visit to a run's page and back (this tab only).
  const [filters, setFilters] = useState<LogbookFilters>(() => keptFilters())
  const [draft, setDraft] = useState<LogbookFilters>(filters)
  const [showFilters, setShowFilters] = useState(false)
  useEffect(() => {
    try { sessionStorage.setItem(KEPT_FILTERS, JSON.stringify(filters)) } catch { /* not kept */ }
  }, [filters])
  const [items, setItems] = useState<TimelineItem[]>([])
  const [next, setNext] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<LogEntry[]>([])
  const [openShown, setOpenShown] = useState(true)
  const [facets, setFacets] = useState<{ authors: string[]; tags: string[] }>({ authors: [], tags: [] })
  const [composing, setComposing] = useState(false)
  const [exporting, setExporting] = useState(false)
  const request = useRef(0)
  const itemsRef = useRef(items)
  itemsRef.current = items

  const types = settings?.types ?? []
  const maxMb = settings?.max_attachment_mb ?? 20

  const load = useCallback(async (quiet = false) => {
    const mine = ++request.current
    if (!quiet) setLoading(true)
    try {
      const page = await getLogbookTimeline(filtersToQuery(filters), null, PAGE)
      if (mine !== request.current) return
      if (quiet) {
        // A quiet reload (an entry written, a run started) keeps the older
        // pages someone has scrolled down to.
        const r = refreshNewest(itemsRef.current, page.items)
        setItems(r.items)
        if (!r.kept) setNext(page.next)
      } else {
        setItems(page.items)
        setNext(page.next)
      }
      setError(null)
    } catch (e) {
      if (mine !== request.current) return
      if (!quiet) setError(serverMessage(e, "No answer from the server"))
    } finally {
      if (mine === request.current) setLoading(false)
    }
    getOpenLogEntries().then(setOpen).catch(() => {})
    getLogbookFacets().then(setFacets).catch(() => {})
  }, [filters])

  useEffect(() => { void load() }, [load])
  // Someone wrote an entry (here, on the dashboard), or a run started or stopped.
  useEffect(() => {
    const again = () => { void load(true) }
    window.addEventListener(LOGBOOK_CHANGED, again)
    window.addEventListener(RUNS_CHANGED, again)
    return () => {
      window.removeEventListener(LOGBOOK_CHANGED, again)
      window.removeEventListener(RUNS_CHANGED, again)
    }
  }, [load])
  const wasRunning = useRef(isRunning)
  useEffect(() => {
    if (wasRunning.current !== isRunning) {
      wasRunning.current = isRunning
      const id = setTimeout(() => { void load(true) }, 1500)
      return () => clearTimeout(id)
    }
  }, [isRunning, load])

  const loadOlder = async () => {
    if (!next) return
    // An older page asked for under other filters (changed meanwhile) or
    // before a reload belongs to a list no longer shown: dropped.
    const mine = request.current
    setLoadingOlder(true)
    try {
      const page = await getLogbookTimeline(filtersToQuery(filters), next, PAGE)
      if (mine !== request.current) return
      setItems((shown) => appendOlder(shown, page.items))
      setNext(page.next)
    } catch (e) {
      toast({ title: "Older entries not loaded", description: serverMessage(e, ""), variant: "destructive" })
    } finally {
      setLoadingOlder(false)
    }
  }

  const problem = filterProblem(draft)
  const apply = (wanted: LogbookFilters) => {
    setDraft(wanted)
    if (!filterProblem(wanted)) setFilters(wanted)
  }
  const filterCount = activeFilterCount(filters)

  const changed = (item: TimelineItem, entry: LogEntry | null) => {
    if (item.kind !== "entry") return
    if (entry === null) setItems((all) => all.filter((i) => itemKey(i) !== itemKey(item)))
    else setItems((all) => all.map((i) => itemKey(i) === itemKey(item) ? { ...item, entry } : i))
    // Answers, the open list and the counts are the server's to say.
    void load(true)
  }

  const download = async (format: "text" | "json" | "zip") => {
    setExporting(true)
    try {
      const query = filtersToQuery({ ...NO_LOGBOOK_FILTERS, from: filters.from, to: filters.to })
      const blob = await exportLogbook(format, { from: query.from, to: query.to })
      const url = URL.createObjectURL(blob)
      const link = document.createElement("a")
      const stamp = new Date().toISOString().slice(0, 10)
      link.href = url
      link.download = `logbook-${stamp}.${format === "text" ? "md" : format}`
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 10_000)
    } catch (e) {
      toast({ title: "Not exported", description: serverMessage(e, ""), variant: "destructive" })
    } finally {
      setExporting(false)
    }
  }
  const scope = exportScope(filters)

  return (
    <div className="mx-auto grid w-full max-w-4xl gap-4">
      {/* ── Writing ─────────────────────────────────────────────────────── */}
      {canOperate && settings && (
        <Card className="border-primary/40">
          {composing ? (
            <>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-2 text-base">
                  <NotebookPen className="h-4 w-4 text-primary" />New entry
                </CardTitle>
              </CardHeader>
              <CardContent>
                <EntryComposer types={types} maxAttachmentMb={maxMb} defaultRun={currentRun} autoFocus idPrefix="new-entry"
                               onCancel={() => setComposing(false)}
                               onDone={() => { setComposing(false); void load(true) }} />
              </CardContent>
            </>
          ) : (
            <CardContent className="flex flex-wrap items-center gap-3 p-3">
              <Button onClick={() => setComposing(true)} className="pointer-coarse:min-h-11">
                <Plus className="mr-1.5 h-4 w-4" />New entry
              </Button>
              {currentRun !== null && (
                <p className="min-w-0 flex-1 text-sm text-muted-foreground">Linked to run {currentRun} by default</p>
              )}
            </CardContent>
          )}
        </Card>
      )}

      {/* ── Still open ──────────────────────────────────────────────────── */}
      {open.length > 0 && (
        <Card className="border-warning/60">
          <CardHeader className="p-3 pb-2">
            <button type="button" onClick={() => setOpenShown(!openShown)} aria-expanded={openShown}
                    className="flex w-full items-center gap-2 text-left">
              <CardTitle className="text-sm">{open.length} open {open.length === 1 ? "item" : "items"}</CardTitle>
              {openShown ? <ChevronUp className="ml-auto h-4 w-4" /> : <ChevronDown className="ml-auto h-4 w-4" />}
            </button>
          </CardHeader>
          {openShown && (
            <CardContent className="grid gap-1.5 p-3 pt-0">
              {open.map((entry) => (
                <button key={entry.id} type="button"
                        onClick={() => apply({ ...NO_LOGBOOK_FILTERS, show: "entries", types: [entry.type], q: entry.subject })}
                        title="Show in the timeline"
                        className="flex flex-wrap items-center gap-x-2 gap-y-0.5 rounded-md border px-2 py-1.5 text-left text-sm hover:bg-muted pointer-coarse:min-h-11">
                  <TypeBadge label={entry.type_label} color={entry.color} />
                  <OpenBadge entry={entry} />
                  <span className="min-w-[10rem] flex-1 break-words font-medium">{entryTitle(entry)}</span>
                  <span className="text-xs text-muted-foreground">
                    {entryAuthor(entry)} · {localDateTime(entry.created)}
                    {entry.run_number !== null ? ` · run ${entry.run_number}` : ""}
                  </span>
                </button>
              ))}
            </CardContent>
          )}
        </Card>
      )}

      {/* ── Search, filters, export ─────────────────────────────────────── */}
      <div className="grid gap-3">
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); apply(draft) }}>
          <div className="relative min-w-[12rem] flex-1">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} aria-label="Search the logbook"
                   placeholder="Search entries and run notes" className="h-9 pl-8 pointer-coarse:min-h-11" />
          </div>
          <Button type="submit" size="sm" className="h-9 pointer-coarse:min-h-11" disabled={!!problem}>Search</Button>
          <Button type="button" variant="outline" size="sm" className="h-9 pointer-coarse:min-h-11"
                  aria-expanded={showFilters} onClick={() => setShowFilters(!showFilters)}>
            <Filter className="mr-1.5 h-3.5 w-3.5" />Filters{filterCount ? ` (${filterCount})` : ""}
          </Button>
          {filterCount > 0 && (
            <Button type="button" variant="ghost" size="sm" className="h-9 pointer-coarse:min-h-11" onClick={() => apply(NO_LOGBOOK_FILTERS)}>
              Clear
            </Button>
          )}
          <Button type="button" variant="outline" size="icon" className="h-9 w-9 pointer-coarse:min-h-11 pointer-coarse:min-w-11"
                  onClick={() => void load()} disabled={loading} aria-label="Reload" title="Reload">
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button type="button" variant="outline" size="sm" className="h-9 pointer-coarse:min-h-11" disabled={exporting}>
                {exporting ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Download className="mr-1.5 h-3.5 w-3.5" />}
                Export
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-72">
              <DropdownMenuLabel className="grid gap-1">
                <span data-export-scope>{scope.label}</span>
                {scope.note && <span className="text-xs font-normal text-muted-foreground">{scope.note}</span>}
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => void download("text")}>Text (.md)</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => void download("json")}>JSON</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => void download("zip")}>Both, with attachments (.zip)</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </form>

        {showFilters && (
          <div className="grid gap-3 rounded-lg border p-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1">
              <Label htmlFor="lb-show" className="text-xs">Show</Label>
              <select id="lb-show" value={draft.show} className={SELECT}
                      onChange={(e) => apply({ ...draft, show: e.target.value as LogbookFilters["show"] })}>
                <option value="all">Entries and runs</option>
                <option value="entries">Entries only</option>
                <option value="runs">Runs only</option>
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="lb-author" className="text-xs">Written or started by</Label>
              <select id="lb-author" value={draft.author} className={SELECT} onChange={(e) => apply({ ...draft, author: e.target.value })}>
                <option value="">Anyone</option>
                {draft.author && !facets.authors.includes(draft.author) && <option value={draft.author}>{draft.author}</option>}
                {facets.authors.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="lb-run" className="text-xs">Run</Label>
              <Input id="lb-run" value={draft.run} inputMode="numeric" placeholder="any" className="h-9 pointer-coarse:min-h-11"
                     onChange={(e) => setDraft({ ...draft, run: e.target.value })} onBlur={() => apply(draft)} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="lb-tag" className="text-xs">Tag</Label>
              <select id="lb-tag" value={draft.tag} className={SELECT} onChange={(e) => apply({ ...draft, tag: e.target.value })}>
                <option value="">Any</option>
                {draft.tag && !facets.tags.includes(draft.tag) && <option value={draft.tag}>{draft.tag}</option>}
                {facets.tags.map((tag) => <option key={tag} value={tag}>{tag}</option>)}
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="lb-from" className="text-xs">From</Label>
              <Input id="lb-from" type="date" value={draft.from} max={draft.to || undefined} className="h-9 pointer-coarse:min-h-11"
                     onChange={(e) => apply({ ...draft, from: e.target.value })} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="lb-to" className="text-xs">To</Label>
              <Input id="lb-to" type="date" value={draft.to} min={draft.from || undefined} className="h-9 pointer-coarse:min-h-11"
                     onChange={(e) => apply({ ...draft, to: e.target.value })} />
            </div>
            <fieldset className="space-y-1 sm:col-span-2">
              <legend className="text-xs font-medium">Entry type, hides runs</legend>
              <div className="flex flex-wrap gap-1.5">
                {types.map((t) => {
                  const on = draft.types.includes(t.value)
                  return (
                    <button key={t.value} type="button" aria-pressed={on}
                            onClick={() => apply({ ...draft, types: on ? draft.types.filter((v) => v !== t.value) : [...draft.types, t.value] })}
                            className={cn("rounded-md pointer-coarse:py-1.5", on ? "ring-2 ring-primary ring-offset-1 ring-offset-background" : "opacity-70 hover:opacity-100")}>
                      <TypeBadge label={t.label} color={t.color} />
                    </button>
                  )
                })}
              </div>
            </fieldset>
            {problem && <p role="alert" className="text-xs text-destructive sm:col-span-2 lg:col-span-4">{problem}</p>}
          </div>
        )}
      </div>

      {/* ── The days ────────────────────────────────────────────────────── */}
      {loading ? (
        <div className="flex items-center justify-center gap-2 py-16 text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />Loading…
        </div>
      ) : error ? (
        <ErrorState title="The logbook did not load"
                    action={<Button variant="outline" size="sm" onClick={() => void load()}>Try again</Button>}>
          {error}
        </ErrorState>
      ) : items.length === 0 ? (
        <EmptyState icon={NotebookPen} title={filterCount ? "No match" : "The logbook is empty"}
                    action={filterCount ? <Button variant="outline" size="sm" onClick={() => apply(NO_LOGBOOK_FILTERS)}>Clear filters</Button> : undefined} />
      ) : (
        <div className="grid gap-5">
          {groupByDay(items).map((group) => (
            <section key={group.day} aria-label={dayHeading(group.day)} className="grid gap-2">
              <h2 className="sticky top-0 z-10 -mx-1 border-b bg-background/95 px-1 py-1.5 text-sm font-semibold backdrop-blur">
                {dayHeading(group.day)}
              </h2>
              {group.items.map((item) => item.kind === "entry" ? (
                <EntryCard key={itemKey(item)} entry={item.entry} types={types} maxAttachmentMb={maxMb} elogOn={elogOn}
                           onChanged={(entry) => changed(item, entry)}
                           onTag={(tag) => apply({ ...filters, tag })} />
              ) : (
                <RunEvent key={itemKey(item)} kind={item.kind} at={item.at} run={item.run} />
              ))}
            </section>
          ))}
          {next ? (
            <Button variant="outline" onClick={() => void loadOlder()} disabled={loadingOlder} className="mx-auto pointer-coarse:min-h-11">
              {loadingOlder && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}Load older
            </Button>
          ) : (
            <p className="text-center text-xs text-muted-foreground">
              {filterCount ? "No older match" : "Start of the logbook"}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
