"use client"

import { useCallback, useEffect, useState } from "react"
import Link from "next/link"
import {
  CheckCircle2, CircleDot, CornerDownRight, History, Loader2, MessageSquare, Pencil, Reply, RotateCcw,
  Send, Trash2,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import { ConfirmAction } from "@/components/ui/confirm-action"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { useToast } from "@/components/ui/use-toast"
import { deleteLogEntry, getLogEntry, postLogEntryToElog, resolveLogEntry } from "@/lib/api"
import {
  entryAuthor, entryTitle, localDateTime, localTime, notifyLogbookChanged, serverMessage, stripeClass,
  type LogEntry, type LogbookType,
} from "@/lib/logbook"
import { runHref } from "@/lib/run-rows"
import { useAccount } from "@/hooks/use-account"
import { cn } from "@/lib/utils"
import { AttachmentView } from "./attachment"
import { EntryComposer } from "./entry-composer"
import { EntryText } from "./entry-text"
import { TypeBadge } from "./type-badge"

const ACTION = "h-8 px-2 text-xs pointer-coarse:min-h-11"

/** Whether an entry of a type that is tracked is still open, as a badge. */
export function OpenBadge({ entry }: { entry: Pick<LogEntry, "trackable" | "resolved" | "resolved_by"> }) {
  if (!entry.trackable) return null
  return entry.resolved ? (
    <span className="inline-flex shrink-0 items-center gap-1 rounded-md border border-success/60 bg-success/10 px-1.5 py-0.5 text-xs font-semibold text-success"
          title={`Marked done ${localDateTime(entry.resolved)}${entry.resolved_by ? ` by ${entry.resolved_by}` : ""}`}>
      <CheckCircle2 className="h-3 w-3" />Done
    </span>
  ) : (
    <span className="inline-flex shrink-0 items-center gap-1 rounded-md border border-warning/70 bg-warning/10 px-1.5 py-0.5 text-xs font-semibold text-warning">
      <CircleDot className="h-3 w-3" />Open
    </span>
  )
}

interface EntryCardProps {
  entry: LogEntry
  types: LogbookType[]
  maxAttachmentMb: number
  /** The entry changed (the new version), or was removed (null), or got an answer. */
  onChanged: (entry: LogEntry | null) => void
  /** The time alone (the day is the heading above) or the date too. */
  showDate?: boolean
  /** Inside a thread: no thread button, no stripe. */
  nested?: boolean
  onTag?: (tag: string) => void
  elogOn?: boolean
}

/**
 * One logbook entry as it is read: what kind, the subject, who and when, the
 * text, the pictures; and what can be done with it by this reader.
 */
export function EntryCard({
  entry, types, maxAttachmentMb, onChanged, showDate = false, nested = false, onTag, elogOn = false,
}: EntryCardProps) {
  const { toast } = useToast()
  const { canOperate } = useAccount()
  const [mode, setMode] = useState<"read" | "edit" | "reply">("read")
  const [busy, setBusy] = useState(false)
  const [history, setHistory] = useState<LogEntry | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [threadOpen, setThreadOpen] = useState(false)

  const act = async (what: () => Promise<void>, failure: string) => {
    setBusy(true)
    try {
      await what()
    } catch (error) {
      toast({ title: failure, description: serverMessage(error, "The server refused."), variant: "destructive" })
    } finally {
      setBusy(false)
    }
  }

  const resolve = (done: boolean) => act(async () => {
    onChanged({ ...entry, ...(await resolveLogEntry(entry.id, done)), replies: entry.replies,
                reply_to_subject: entry.reply_to_subject })
    notifyLogbookChanged()
  }, "Not changed")

  const remove = () => act(async () => {
    await deleteLogEntry(entry.id)
    notifyLogbookChanged()
    onChanged(null)
    toast({ title: "Entry deleted", description: "The audit trail keeps what it said." })
  }, "Not deleted")

  const toElog = () => act(async () => {
    const posted = await postLogEntryToElog(entry.id)
    onChanged({ ...entry, elog_id: posted.elog_id })
    toast({ title: "Posted to the ELOG", description: `As entry #${posted.elog_id}.` })
  }, "Not posted to the ELOG")

  const openHistory = () => {
    setHistoryOpen(true)
    setHistory(null)
    getLogEntry(entry.id).then(setHistory).catch(() => setHistoryOpen(false))
  }

  if (mode === "edit") {
    return (
      <div className={cn("rounded-lg border bg-card p-3", !nested && "border-l-4", !nested && stripeClass(entry.color))}>
        <p className="mb-2 text-xs text-muted-foreground">
          Editing the entry of {localDateTime(entry.created)}. What it says now stays readable under History.
        </p>
        <EntryComposer types={types} maxAttachmentMb={maxAttachmentMb} editing={entry} idPrefix={`edit-${entry.id}`}
                       onCancel={() => setMode("read")}
                       onDone={(saved) => {
                         setMode("read")
                         onChanged({ ...entry, ...saved, replies: entry.replies, reply_to_subject: entry.reply_to_subject })
                       }} />
      </div>
    )
  }

  const title = entry.subject.trim()
  return (
    <article className={cn("min-w-0 rounded-lg border bg-card p-3", !nested && "border-l-4", !nested && stripeClass(entry.color),
                           entry.trackable && entry.resolved && "opacity-80")}>
      <header className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <TypeBadge label={entry.type_label} color={entry.color} />
        <OpenBadge entry={entry} />
        {title && <h3 className="min-w-0 break-words text-sm font-semibold [overflow-wrap:anywhere]">{title}</h3>}
        <time dateTime={entry.created} title={localDateTime(entry.created)}
              className="ml-auto shrink-0 font-mono text-xs tabular-nums text-muted-foreground">
          {showDate ? localDateTime(entry.created) : localTime(entry.created)}
        </time>
      </header>

      <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
        <span>{entryAuthor(entry)}</span>
        {entry.run_number !== null && (
          <Link href={runHref(entry.run_number)} className="font-medium text-primary underline underline-offset-2">
            run {entry.run_number}
          </Link>
        )}
        {entry.tags.map((tag) => onTag ? (
          <button key={tag} type="button" onClick={() => onTag(tag)} title={`Show only entries tagged ${tag}`}
                  className="rounded-full border px-1.5 hover:bg-muted">#{tag}</button>
        ) : (
          <span key={tag} className="rounded-full border px-1.5">#{tag}</span>
        ))}
        {entry.edited && (
          <span title={`Edited ${localDateTime(entry.edited)}${entry.edited_by ? ` by ${entry.edited_by}` : ""}`}>
            · edited
          </span>
        )}
        {entry.elog_id !== null && <span>· in the ELOG as #{entry.elog_id}</span>}
      </p>

      {!nested && entry.reply_to && (
        <button type="button" onClick={() => setThreadOpen(true)}
                className="mt-1 flex max-w-full items-center gap-1 text-left text-xs text-muted-foreground hover:text-foreground">
          <CornerDownRight className="h-3.5 w-3.5 shrink-0" />
          <span className="min-w-0 truncate">In answer to: {entry.reply_to_subject || "an earlier entry"}</span>
        </button>
      )}

      <EntryText value={entry.text} className="mt-2" />

      {entry.attachments.length > 0 && (
        <div className="mt-3 flex flex-wrap items-start gap-2">
          {entry.attachments.map((a) => <AttachmentView key={a.name} entryId={entry.id} attachment={a} />)}
        </div>
      )}

      <footer className="mt-2 flex flex-wrap items-center gap-1">
        {!nested && (entry.replies ?? 0) > 0 && (
          <Button variant="outline" size="sm" className={ACTION} onClick={() => setThreadOpen(true)}>
            <MessageSquare className="mr-1 h-3.5 w-3.5" />
            {entry.replies} {entry.replies === 1 ? "answer" : "answers"}
          </Button>
        )}
        {canOperate && !nested && (
          <Button variant="ghost" size="sm" className={ACTION} onClick={() => setMode(mode === "reply" ? "read" : "reply")}>
            <Reply className="mr-1 h-3.5 w-3.5" />Answer
          </Button>
        )}
        {entry.can_resolve && (entry.resolved ? (
          <Button variant="ghost" size="sm" className={ACTION} disabled={busy} onClick={() => void resolve(false)}>
            <RotateCcw className="mr-1 h-3.5 w-3.5" />Open again
          </Button>
        ) : (
          <Button variant="outline" size="sm" className={ACTION} disabled={busy} onClick={() => void resolve(true)}>
            <CheckCircle2 className="mr-1 h-3.5 w-3.5" />Mark done
          </Button>
        ))}
        {entry.can_edit && (
          <Button variant="ghost" size="sm" className={ACTION} onClick={() => setMode("edit")}>
            <Pencil className="mr-1 h-3.5 w-3.5" />Edit
          </Button>
        )}
        {entry.revision_count > 0 && (
          <Button variant="ghost" size="sm" className={ACTION} onClick={openHistory}>
            <History className="mr-1 h-3.5 w-3.5" />History ({entry.revision_count})
          </Button>
        )}
        {elogOn && canOperate && entry.elog_id === null && (
          <Button variant="ghost" size="sm" className={ACTION} disabled={busy} onClick={() => void toElog()}>
            <Send className="mr-1 h-3.5 w-3.5" />Post to ELOG
          </Button>
        )}
        {entry.can_delete && (
          <ConfirmAction
            trigger={
              <Button variant="ghost" size="sm" className={cn(ACTION, "text-destructive hover:text-destructive")} disabled={busy}>
                <Trash2 className="mr-1 h-3.5 w-3.5" />Delete
              </Button>
            }
            title="Delete this logbook entry?"
            description={<>
              <p>&ldquo;{entryTitle(entry)}&rdquo; by {entryAuthor(entry)} and its attachments are removed from the logbook.</p>
              <p>The audit trail records that you deleted it, and what it said.</p>
            </>}
            confirmLabel="Delete the entry"
            onConfirm={remove}
          />
        )}
        {busy && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />}
      </footer>

      {mode === "reply" && (
        <div className="mt-3 border-t pt-3">
          <EntryComposer types={types} maxAttachmentMb={maxAttachmentMb} replyTo={entry} defaultRun={entry.run_number}
                         idPrefix={`reply-${entry.id}`} autoFocus onCancel={() => setMode("read")}
                         onDone={() => {
                           setMode("read")
                           // The list reads again: the answer is an entry of its own.
                           onChanged({ ...entry, replies: (entry.replies ?? 0) + (entry.reply_to ? 0 : 1) })
                         }} />
        </div>
      )}

      <Dialog open={historyOpen} onOpenChange={setHistoryOpen}>
        <DialogContent className="max-h-[90vh] w-[calc(100%-1rem)] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="pr-8">Earlier versions</DialogTitle>
            <DialogDescription>
              What this entry said before each edit, oldest first. Nothing that was written is lost.
            </DialogDescription>
          </DialogHeader>
          {!history ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Reading…</p>
          ) : (
            <ol className="grid gap-3">
              {(history.revisions ?? []).map((revision, i) => (
                <li key={i} className="rounded-md border p-3">
                  <p className="text-xs text-muted-foreground">
                    Version {i + 1} · written {localDateTime(revision.at)}{revision.by ? ` by ${revision.by}` : ""}
                    {revision.type_label ? ` · ${revision.type_label}` : ""}
                    {revision.run_number !== null ? ` · run ${revision.run_number}` : ""}
                    {revision.tags.length ? ` · ${revision.tags.map((t) => `#${t}`).join(" ")}` : ""}
                  </p>
                  {revision.subject && <p className="mt-1 text-sm font-semibold">{revision.subject}</p>}
                  <EntryText value={revision.text} className="mt-1" />
                </li>
              ))}
              <li className="rounded-md border border-primary/40 p-3">
                <p className="text-xs text-muted-foreground">
                  Now · edited {localDateTime(history.edited)}{history.edited_by ? ` by ${history.edited_by}` : ""}
                </p>
                {history.subject && <p className="mt-1 text-sm font-semibold">{history.subject}</p>}
                <EntryText value={history.text} className="mt-1" />
              </li>
            </ol>
          )}
        </DialogContent>
      </Dialog>

      {threadOpen && (
        <ThreadDialog entryId={entry.id} types={types} maxAttachmentMb={maxAttachmentMb}
                      onClose={() => setThreadOpen(false)} onChanged={() => onChanged(entry)} />
      )}
    </article>
  )
}

/** An entry with everything answered to it, oldest first, and room for one more answer. */
function ThreadDialog({ entryId, types, maxAttachmentMb, onClose, onChanged }: {
  entryId: string
  types: LogbookType[]
  maxAttachmentMb: number
  onClose: () => void
  onChanged: () => void
}) {
  const { canOperate } = useAccount()
  const [thread, setThread] = useState<LogEntry[] | null>(null)
  const [failed, setFailed] = useState(false)
  const load = useCallback(
    () => getLogEntry(entryId).then((e) => setThread(e.thread ?? [])).catch(() => setFailed(true)),
    [entryId])
  useEffect(() => { void load() }, [load])

  const first = thread?.[0]
  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent className="max-h-[92vh] w-[calc(100%-1rem)] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="pr-8">{first ? entryTitle(first) || "Thread" : "Thread"}</DialogTitle>
          <DialogDescription>The entry and what was answered to it, oldest first.</DialogDescription>
        </DialogHeader>
        {failed ? (
          <p role="alert" className="text-sm text-destructive">The thread could not be read.</p>
        ) : !thread ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Reading…</p>
        ) : (
          <div className="grid gap-2">
            {thread.map((item, i) => (
              <div key={item.id} className={cn(i > 0 && "ml-3 sm:ml-6")}>
                <EntryCard entry={item} types={types} maxAttachmentMb={maxAttachmentMb} showDate nested
                           onChanged={(changed) => {
                             if (changed === null) setThread((all) => (all ?? []).filter((e) => e.id !== item.id))
                             else if (changed.id === item.id) setThread((all) => (all ?? []).map((e) => e.id === item.id ? { ...e, ...changed } : e))
                             void load()
                             onChanged()
                           }} />
              </div>
            ))}
            {canOperate && first && (
              <div className="ml-3 rounded-lg border p-3 sm:ml-6">
                <EntryComposer types={types} maxAttachmentMb={maxAttachmentMb} replyTo={first} defaultRun={first.run_number}
                               idPrefix={`thread-${first.id}`} onDone={() => { void load(); onChanged() }} />
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
