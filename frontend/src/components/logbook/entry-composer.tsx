"use client"

import { useEffect, useRef, useState } from "react"
import { Loader2, Paperclip, Save, Table2, X } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { useToast } from "@/components/ui/use-toast"
import {
  addLogAttachments, createLogEntry, deleteLogAttachment, getElogSettings, getRunSummary, postLogEntryToElog,
  updateLogEntry,
} from "@/lib/api"
import {
  attachmentProblem, dotClass, formatBytes, notifyLogbookChanged, parseTags, pastedName, serverMessage,
  type LogEntry, type LogbookType,
} from "@/lib/logbook"
import { rememberNoteAuthor, savedNoteAuthor } from "@/lib/run-actions"
import { useAccount } from "@/hooks/use-account"
import { useSite } from "@/store/site-store"
import { cn } from "@/lib/utils"
import { AttachmentView } from "./attachment"

const SELECT = "flex h-9 w-full rounded-md border border-input bg-background px-2 text-sm pointer-coarse:min-h-11"

interface ComposerProps {
  types: LogbookType[]
  maxAttachmentMb: number
  /** The run a new entry is about unless the writer says otherwise. */
  defaultRun?: number | null
  /** The run cannot be changed (the composer on a run's own page). */
  lockRun?: boolean
  /** Answering this entry. */
  replyTo?: LogEntry
  /** Changing this entry instead of writing a new one. */
  editing?: LogEntry
  onDone: (entry: LogEntry) => void
  onCancel?: () => void
  autoFocus?: boolean
  idPrefix?: string
}

/**
 * Writing a logbook entry: what kind, a subject, the text, the run it is
 * about, tags and files. A screenshot can be pasted into the text or dropped
 * on the form. The same form answers an entry and edits one.
 */
export function EntryComposer({
  types, maxAttachmentMb, defaultRun = null, lockRun = false, replyTo, editing, onDone, onCancel,
  autoFocus = false, idPrefix = "entry",
}: ComposerProps) {
  const { toast } = useToast()
  const { username } = useAccount()
  const site = useSite()
  const [type, setType] = useState(editing?.type ?? types[0]?.value ?? "")
  const [subject, setSubject] = useState(editing?.subject ?? "")
  const [text, setText] = useState(editing?.text ?? "")
  const [run, setRun] = useState(
    editing ? (editing.run_number === null ? "" : String(editing.run_number))
      : defaultRun === null || defaultRun === undefined ? "" : String(defaultRun))
  // Until the writer touches the run, it follows the run being taken.
  const runTouched = useRef(!!editing)
  const [tags, setTags] = useState((editing?.tags ?? []).join(", "))
  const [signed, setSigned] = useState("")
  const [files, setFiles] = useState<File[]>([])
  const [kept, setKept] = useState(editing?.attachments ?? [])
  const [toElog, setToElog] = useState(false)
  const [elogOn, setElogOn] = useState(false)
  const [saving, setSaving] = useState(false)
  // Run table: which runs (the entry's run, or the latest, when left empty).
  const [tableRuns, setTableRuns] = useState<string | null>(null)
  const [tableBusy, setTableBusy] = useState(false)
  const textArea = useRef<HTMLTextAreaElement>(null)

  // The table goes where the cursor is, on lines of its own.
  const insertRunTable = async () => {
    if (tableRuns === null) return
    setTableBusy(true)
    try {
      const out = await getRunSummary(tableRuns.trim() || undefined)
      if (!out.markdown) {
        toast({ title: out.missing.length ? `No run ${out.missing.join(", ")}` : "No run yet", variant: "destructive" })
        return
      }
      const el = textArea.current
      const at = el ? el.selectionStart : text.length
      const before = text.slice(0, at), after = text.slice(at)
      const block = (before && !before.endsWith("\n\n") ? (before.endsWith("\n") ? "\n" : "\n\n") : "")
        + out.markdown + (after.startsWith("\n") ? "\n" : "\n\n")
      setText(before + block + after)
      setTableRuns(null)
      if (out.missing.length) toast({ title: `Not found: run ${out.missing.join(", ")}` })
    } catch (e) {
      toast({ title: "No run table", description: serverMessage(e, "The server did not answer."), variant: "destructive" })
    } finally {
      setTableBusy(false)
    }
  }
  const [dragging, setDragging] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  useEffect(() => { setSigned(savedNoteAuthor()) }, [])
  // The run follows the one going only while the form is empty: an entry
  // being written about run 12 stays about run 12 when run 13 starts.
  const started = !!(text.trim() || subject.trim() || files.length)
  useEffect(() => {
    if (!runTouched.current && !lockRun && !started) setRun(defaultRun === null || defaultRun === undefined ? "" : String(defaultRun))
  }, [defaultRun, lockRun]) // eslint-disable-line react-hooks/exhaustive-deps
  // A type that was removed while the form was open.
  useEffect(() => {
    if (types.length && !types.some((t) => t.value === type) && !editing) setType(types[0].value)
  }, [types, type, editing])
  const elogModule = site.has("elog")
  useEffect(() => {
    if (!elogModule || editing) return
    getElogSettings().then((s) => setElogOn(!!s.enabled && !!s.url)).catch(() => setElogOn(false))
  }, [elogModule, editing])

  const addFiles = (incoming: File[]) => {
    const accepted: File[] = []
    for (const file of incoming) {
      const problem = attachmentProblem(file, maxAttachmentMb)
      if (problem) toast({ title: "Not attached", description: problem, variant: "destructive" })
      else accepted.push(file)
    }
    if (accepted.length) setFiles((all) => [...all, ...accepted])
  }

  const onPaste = (event: React.ClipboardEvent) => {
    const pasted = Array.from(event.clipboardData?.files ?? [])
    if (!pasted.length) return
    // Pictures from the clipboard are all called "image.png": name them by the time.
    event.preventDefault()
    addFiles(pasted.map((file, i) => file.type.startsWith("image/")
      ? new File([file], pastedName(file.type, new Date(Date.now() + i * 1000)), { type: file.type })
      : file))
  }

  const runText = run.trim()
  const runProblem = runText && !/^\d+$/.test(runText) ? "The run is a number." : null
  const empty = !subject.trim() && !text.trim()
  const typeNow = types.find((t) => t.value === type)

  const submit = async () => {
    if (empty || runProblem || saving) return
    setSaving(true)
    try {
      const fields = {
        type, subject: subject.trim(), text,
        run_number: runText ? Number(runText) : null,
        tags: parseTags(tags),
      }
      let entry: LogEntry
      if (editing) {
        entry = await updateLogEntry(editing.id, fields)
      } else {
        const name = signed.trim()
        if (name) rememberNoteAuthor(name)
        entry = await createLogEntry({ ...fields, signed: name || undefined, reply_to: replyTo?.id })
      }
      if (files.length) {
        try {
          const after = await addLogAttachments(entry.id, files)
          entry = { ...entry, attachments: after.attachments }
          if (after.problems?.length) {
            toast({ title: "Some files were not attached", description: after.problems.join(" "), variant: "destructive" })
          }
        } catch (error) {
          // The entry is written; say that only the files are missing.
          toast({ title: "Entry saved without its files",
                  description: serverMessage(error, ""), variant: "destructive" })
        }
      }
      if (toElog && !editing) {
        try {
          const posted = await postLogEntryToElog(entry.id)
          entry = { ...entry, elog_id: posted.elog_id }
        } catch (error) {
          toast({ title: "Saved here, but not posted to the ELOG",
                  description: serverMessage(error, ""), variant: "destructive" })
        }
      }
      notifyLogbookChanged()
      if (!editing) {
        setSubject(""); setText(""); setTags(""); setFiles([])
      }
      onDone(entry)
    } catch (error) {
      toast({ title: editing ? "Not saved" : "Entry not written",
              description: serverMessage(error, ""), variant: "destructive" })
    } finally {
      setSaving(false)
    }
  }

  const removeKept = async (name: string) => {
    if (!editing) return
    try {
      const after = await deleteLogAttachment(editing.id, name)
      setKept(after.attachments)
      notifyLogbookChanged()
    } catch (error) {
      toast({ title: "Not removed", description: serverMessage(error, "The server did not remove the file."), variant: "destructive" })
    }
  }

  return (
    <form
      className={cn("grid gap-3 rounded-lg", dragging && "outline-dashed outline-2 outline-offset-4 outline-primary")}
      onSubmit={(e) => { e.preventDefault(); void submit() }}
      onDragOver={(e) => { if (e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); setDragging(true) } }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        if (!e.dataTransfer?.files?.length) return
        e.preventDefault()
        setDragging(false)
        addFiles(Array.from(e.dataTransfer.files))
      }}
    >
      <div className="grid gap-3 sm:grid-cols-[minmax(9rem,12rem)_minmax(0,1fr)]">
        <div className="grid gap-1">
          <Label htmlFor={`${idPrefix}-type`} className="text-xs">Kind of entry</Label>
          <div className="flex items-center gap-2">
            <span className={cn("h-3 w-3 shrink-0 rounded-full", dotClass(typeNow?.color ?? editing?.color ?? "slate"))} aria-hidden="true" />
            <select id={`${idPrefix}-type`} value={type} onChange={(e) => setType(e.target.value)} className={SELECT}>
              {editing && !types.some((t) => t.value === editing.type) && (
                <option value={editing.type}>{editing.type_label}</option>
              )}
              {types.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            </select>
          </div>
        </div>
        <div className="grid gap-1">
          <Label htmlFor={`${idPrefix}-subject`} className="text-xs">Subject</Label>
          <Input id={`${idPrefix}-subject`} value={subject} maxLength={200} autoComplete="off" autoFocus={autoFocus}
                 placeholder={replyTo ? "Optional" : "Chiller alarm"}
                 className="h-9 pointer-coarse:min-h-11" onChange={(e) => setSubject(e.target.value)} />
        </div>
      </div>

      <div className="grid gap-1">
        <Label htmlFor={`${idPrefix}-text`} className="text-xs">Text</Label>
        <Textarea id={`${idPrefix}-text`} ref={textArea} value={text} rows={replyTo ? 3 : 5} onChange={(e) => setText(e.target.value)}
                  onPaste={onPaste} className="min-h-24 text-sm"
                  placeholder="Paste a screenshot here if needed"
                  onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); void submit() } }} />
        <p className="text-xs text-muted-foreground">
          - item, **bold**, `code`, links and tables are formatted.
        </p>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <div className="grid gap-1">
          <Label htmlFor={`${idPrefix}-run`} className="text-xs">About run</Label>
          <Input id={`${idPrefix}-run`} value={run} inputMode="numeric" autoComplete="off" disabled={lockRun}
                 placeholder="none" className="h-9 pointer-coarse:min-h-11" aria-invalid={!!runProblem}
                 onChange={(e) => { runTouched.current = true; setRun(e.target.value) }} />
        </div>
        <div className="grid gap-1">
          <Label htmlFor={`${idPrefix}-tags`} className="text-xs">Tags</Label>
          <Input id={`${idPrefix}-tags`} value={tags} autoComplete="off" placeholder="vacuum, detector 2"
                 className="h-9 pointer-coarse:min-h-11" onChange={(e) => setTags(e.target.value)} />
        </div>
        {!editing && (
          <div className="grid gap-1">
            <Label htmlFor={`${idPrefix}-signed`} className="text-xs">Your name</Label>
            <Input id={`${idPrefix}-signed`} value={signed} maxLength={40} autoComplete="name"
                   placeholder={username || "Anna"} className="h-9 pointer-coarse:min-h-11"
                   onChange={(e) => setSigned(e.target.value)} />
          </div>
        )}
      </div>
      {runProblem && <p role="alert" className="text-xs text-destructive">{runProblem}</p>}

      {(kept.length > 0 || files.length > 0) && (
        <div className="flex flex-wrap items-start gap-3">
          {editing && kept.map((a) => (
            <AttachmentView key={a.name} entryId={editing.id} attachment={a} onRemove={() => void removeKept(a.name)} />
          ))}
          {files.map((file, i) => (
            <span key={`${file.name}-${i}`} className="inline-flex max-w-full items-center gap-1.5 rounded-md border bg-muted/40 px-2 py-1 text-xs">
              <Paperclip className="h-3.5 w-3.5 shrink-0" />
              <span className="min-w-0 break-all">{file.name}</span>
              <span className="shrink-0 text-muted-foreground">{formatBytes(file.size)}</span>
              <button type="button" aria-label={`Do not attach ${file.name}`} className="rounded p-0.5 hover:text-destructive"
                      onClick={() => setFiles((all) => all.filter((_, j) => j !== i))}>
                <X className="h-3.5 w-3.5" />
              </button>
            </span>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <input ref={fileInput} type="file" multiple className="hidden"
               onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = "" }} />
        <Button type="button" variant="outline" size="sm" className="pointer-coarse:min-h-11"
                onClick={() => fileInput.current?.click()} title={`Up to ${maxAttachmentMb} MB each`}>
          <Paperclip className="mr-1.5 h-3.5 w-3.5" />Attach files
        </Button>
        {tableRuns === null ? (
          <Button type="button" variant="outline" size="sm" className="pointer-coarse:min-h-11"
                  onClick={() => setTableRuns(run.trim())}>
            <Table2 className="mr-1.5 h-3.5 w-3.5" />Run table
          </Button>
        ) : (
          <span className="flex items-center gap-1.5">
            <Input aria-label="Runs for the table" value={tableRuns} autoFocus autoComplete="off"
                   placeholder="latest, or 12, 15-18" className="h-8 w-44 pointer-coarse:min-h-11"
                   onChange={(e) => setTableRuns(e.target.value)}
                   onKeyDown={(e) => {
                     if (e.key === "Enter") { e.preventDefault(); void insertRunTable() }
                     if (e.key === "Escape") { e.preventDefault(); setTableRuns(null) }
                   }} />
            <Button type="button" size="sm" className="pointer-coarse:min-h-11" disabled={tableBusy}
                    onClick={() => void insertRunTable()}>
              {tableBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : "Insert"}
            </Button>
            <Button type="button" variant="ghost" size="icon" className="h-8 w-8" aria-label="Close"
                    onClick={() => setTableRuns(null)}><X className="h-4 w-4" /></Button>
          </span>
        )}
        {elogOn && !editing && (
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input type="checkbox" className="h-4 w-4" checked={toElog} onChange={(e) => setToElog(e.target.checked)} />
            Also post to the ELOG
          </label>
        )}
        <span className="ml-auto flex flex-wrap gap-2">
          {onCancel && (
            <Button type="button" variant="ghost" size="sm" className="pointer-coarse:min-h-11" onClick={onCancel} disabled={saving}>
              Cancel
            </Button>
          )}
          <Button type="submit" size="sm" className="pointer-coarse:min-h-11" disabled={saving || empty || !!runProblem}>
            {saving ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Save className="mr-1.5 h-4 w-4" />}
            {editing ? "Save changes" : replyTo ? "Add answer" : "Add to logbook"}
          </Button>
        </span>
      </div>
    </form>
  )
}
