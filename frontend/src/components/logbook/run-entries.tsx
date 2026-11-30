"use client"

import { useCallback, useEffect, useState } from "react"
import { NotebookPen, Plus } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { getLogbookTimeline } from "@/lib/api"
import { LOGBOOK_CHANGED, type LogEntry } from "@/lib/logbook"
import { useAccount } from "@/hooks/use-account"
import { EntryCard } from "./entry-card"
import { EntryComposer } from "./entry-composer"
import { useElogOn, useLogbookTypes } from "./timeline"

/**
 * On a run's own page: the logbook entries that refer to this run, oldest
 * first, and a way to add one. (The run's notes are a field of the run, shown
 * above; these are entries of the logbook.)
 */
export function RunLogEntries({ runNumber }: { runNumber: number }) {
  const { canOperate } = useAccount()
  const settings = useLogbookTypes()
  const elogOn = useElogOn()
  const [entries, setEntries] = useState<LogEntry[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [composing, setComposing] = useState(false)

  const load = useCallback(() => {
    getLogbookTimeline({ run: String(runNumber), show: "entries" }, null, 200)
      .then((page) => {
        const found = page.items.flatMap((item) => item.kind === "entry" ? [item.entry] : [])
        setEntries(found.reverse())
        setFailed(false)
      })
      .catch(() => setFailed(true))
  }, [runNumber])

  useEffect(() => {
    load()
    window.addEventListener(LOGBOOK_CHANGED, load)
    return () => window.removeEventListener(LOGBOOK_CHANGED, load)
  }, [load])

  const types = settings?.types ?? []
  const maxMb = settings?.max_attachment_mb ?? 20

  return (
    <Card className="lg:col-span-3">
      <CardHeader className="flex flex-row flex-wrap items-center gap-2 pb-3">
        <CardTitle className="flex items-center gap-2 text-sm">
          <NotebookPen className="h-4 w-4 text-primary" />
          Logbook entries about this run{entries?.length ? ` (${entries.length})` : ""}
        </CardTitle>
        {canOperate && settings && !composing && (
          <Button size="sm" variant="outline" className="ml-auto pointer-coarse:min-h-11" onClick={() => setComposing(true)}>
            <Plus className="mr-1.5 h-3.5 w-3.5" />Add an entry
          </Button>
        )}
      </CardHeader>
      <CardContent className="grid gap-2">
        {composing && (
          <div className="rounded-lg border border-primary/40 p-3">
            <EntryComposer types={types} maxAttachmentMb={maxMb} defaultRun={runNumber} lockRun autoFocus
                           idPrefix={`run-${runNumber}-entry`} onCancel={() => setComposing(false)}
                           onDone={() => { setComposing(false); load() }} />
          </div>
        )}
        {failed ? (
          <p role="alert" className="text-sm text-destructive">The entries could not be read.</p>
        ) : entries === null ? (
          <p className="text-sm text-muted-foreground">Reading…</p>
        ) : entries.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No logbook entry refers to this run. A problem, a change or a remark about it can be added here
            and appears in the Logbook timeline.
          </p>
        ) : entries.map((entry) => (
          <EntryCard key={entry.id} entry={entry} types={types} maxAttachmentMb={maxMb} showDate elogOn={elogOn}
                     onChanged={() => load()} />
        ))}
      </CardContent>
    </Card>
  )
}
