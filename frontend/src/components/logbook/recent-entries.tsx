"use client"

import { useEffect, useState } from "react"
import Link from "next/link"
import { ChevronRight, NotebookPen } from "lucide-react"

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { QuickNoteButton } from "@/components/run-notes-editor"
import { getLogbookTimeline } from "@/lib/api"
import { LOGBOOK_CHANGED, entryAuthor, entryTitle, localDateTime, type LogEntry } from "@/lib/logbook"
import { useAccount } from "@/hooks/use-account"
import { useRunStatus } from "@/hooks/use-run-status"
import { OpenBadge } from "./entry-card"
import { TypeBadge } from "./type-badge"

const SHOWN = 4

/**
 * On the overview: the last few logbook entries, and the quick entry box
 * (the same one the run card and the phone run bar open). Read again when
 * someone writes, and once a minute for what colleagues wrote elsewhere.
 */
export function RecentLogEntries() {
  const { canOperate } = useAccount()
  const isRunning = useRunStatus((s) => s.isRunning)
  const runNumber = useRunStatus((s) => s.runNumber)
  const saving = useRunStatus((s) => s.saving)
  const [entries, setEntries] = useState<LogEntry[] | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let active = true
    const load = () => getLogbookTimeline({ show: "entries" }, null, SHOWN)
      .then((page) => {
        if (!active) return
        setEntries(page.items.flatMap((item) => item.kind === "entry" ? [item.entry] : []))
        setFailed(false)
      })
      .catch(() => { if (active) setFailed(true) })
    load()
    const id = setInterval(load, 60_000)
    window.addEventListener(LOGBOOK_CHANGED, load)
    return () => {
      active = false
      clearInterval(id)
      window.removeEventListener(LOGBOOK_CHANGED, load)
    }
  }, [])

  return (
    <Card>
      <CardHeader className="flex flex-row items-center gap-2 space-y-0 p-4 pb-2">
        <CardTitle className="flex items-center gap-2 text-sm">
          <NotebookPen className="h-4 w-4 text-primary" />Logbook
        </CardTitle>
        {canOperate && (
          <QuickNoteButton runNumber={isRunning && saving !== false ? runNumber : null} withoutRun
                           label="Quick entry" className="ml-auto h-7 shrink-0 px-2 text-xs" />
        )}
        <Link href="/logbook" className={`${canOperate ? "" : "ml-auto "}flex items-center text-xs text-muted-foreground hover:text-foreground`}>
          All<ChevronRight className="h-3.5 w-3.5" />
        </Link>
      </CardHeader>
      <CardContent className="grid gap-1 p-4 pt-0">
        {failed && entries === null ? (
          <p className="text-sm text-muted-foreground">The logbook could not be read.</p>
        ) : entries === null ? (
          <p className="text-sm text-muted-foreground">Reading…</p>
        ) : entries.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing written yet. Notes, problems and changes to the set-up go here.</p>
        ) : entries.map((entry) => (
          <Link key={entry.id} href="/logbook"
                className="flex flex-wrap items-center gap-x-2 gap-y-0.5 rounded-md px-1 py-1 text-sm hover:bg-muted">
            <TypeBadge label={entry.type_label} color={entry.color} />
            <OpenBadge entry={entry} />
            <span className="min-w-0 flex-1 truncate font-medium">{entryTitle(entry)}</span>
            <span className="text-xs text-muted-foreground">
              {entryAuthor(entry)} · {localDateTime(entry.created)}
            </span>
          </Link>
        ))}
      </CardContent>
    </Card>
  )
}
