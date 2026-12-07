"use client"

import Link from "next/link"
import { Play, Square } from "lucide-react"

import { formatCharge } from "@/lib/format-charge"
import { formatDuration, localDateTime, localTime, splitRunNotes, type TimelineRun } from "@/lib/logbook"
import { runHref } from "@/lib/run-rows"
import { cn } from "@/lib/utils"
import { useRunStatus } from "@/hooks/use-run-status"
import { EntryText } from "./entry-text"

const FLAG: Record<string, { label: string; cls: string }> = {
  good: { label: "Good", cls: "border-success/60 bg-success/10 text-success" },
  bad: { label: "Bad", cls: "border-destructive/60 bg-destructive/10 text-destructive" },
  unknown: { label: "Not flagged", cls: "border-border text-muted-foreground" },
}

/** A run's notes, each stamped quick note on a line of its own with who and when. */
export function RunNotes({ notes, className }: { notes: string; className?: string }) {
  const pieces = splitRunNotes(notes)
  if (!pieces.length) return null
  return (
    <div className={cn("grid gap-1.5", className)}>
      {pieces.map((piece, i) => piece.stamp ? (
        <div key={i} className="grid gap-x-2 text-sm sm:grid-cols-[auto_minmax(0,1fr)]">
          <span className="whitespace-nowrap font-mono text-xs leading-6 text-muted-foreground">
            {piece.stamp}{piece.author ? ` · ${piece.author}` : ""}
          </span>
          <EntryText value={piece.text} />
        </div>
      ) : (
        <EntryText key={i} value={piece.text} />
      ))}
    </div>
  )
}

/**
 * What the system knows by itself, in the timeline: a run started, a run
 * stopped. The stop carries what the run was (duration, charge, flag) and its
 * notes as readable text; a run still going shows its notes at its start.
 */
export function RunEvent({ kind, at, run, showDate = false }: {
  kind: "run_start" | "run_stop"
  at: string
  run: TimelineRun
  showDate?: boolean
}) {
  const stop = kind === "run_stop"
  const going = useRunStatus((s) => s.isRunning && s.runNumber === run.run_number)
  const flag = FLAG[run.flag] ?? FLAG.unknown
  const notes = stop || !run.end ? run.notes : ""
  const Icon = stop ? Square : Play
  return (
    <article className="min-w-0 rounded-lg border border-dashed bg-muted/30 p-3">
      <header className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="inline-flex shrink-0 items-center gap-1 rounded-md border bg-background px-1.5 py-0.5 text-xs font-semibold">
          <Icon className={cn("h-3 w-3", stop ? "text-muted-foreground" : "text-success")} aria-hidden="true" />
          {stop ? "Run stopped" : "Run started"}
        </span>
        <Link href={runHref(run.run_number)} className="text-sm font-semibold underline underline-offset-2 hover:text-primary">
          Run {run.run_number}
        </Link>
        {run.name && <span className="min-w-0 break-words text-sm [overflow-wrap:anywhere]">{run.name}</span>}
        {run.run_type_label && <span className="text-xs text-muted-foreground">({run.run_type_label})</span>}
        <time dateTime={at} title={localDateTime(at)}
              className="ml-auto shrink-0 font-mono text-xs tabular-nums text-muted-foreground">
          {showDate ? localDateTime(at) : localTime(at)}
        </time>
      </header>
      <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
        {stop ? (
          <>
            {run.stopped_by && <span>stopped by {run.stopped_by === 'server' ? 'the server' : run.stopped_by} ·</span>}
            {run.duration_s !== null && <span>lasted {formatDuration(run.duration_s)}</span>}
            {run.charge !== null && <span>· charge {formatCharge(run.charge)}</span>}
            <span className={cn("rounded-md border px-1.5 font-semibold", flag.cls)}>{flag.label}</span>
          </>
        ) : (
          <>
            {run.username && <span>started by {run.username}</span>}
            {!run.end && <span>· {going ? "running" : "no stop recorded"}</span>}
          </>
        )}
      </p>
      {notes.trim() && (
        <div className="mt-2 border-t pt-2">
          <p className="mb-1 text-xs font-semibold text-muted-foreground">Notes of the run</p>
          <RunNotes notes={notes} />
        </div>
      )}
    </article>
  )
}
