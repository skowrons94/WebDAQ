"use client"

import { useEffect, useRef, useState } from "react"
import ReactMarkdown from "react-markdown"
import remarkGfm from "remark-gfm"
import {
  Bold,
  Code2,
  Eye,
  Heading2,
  Italic,
  Link2,
  List,
  ListOrdered,
  MessageSquareQuote,
  Pencil,
  RotateCcw,
  Save,
  Columns2,
} from "lucide-react"

import { createLogEntry, getLogbookTypes, getMe, updateRunNotes } from "@/lib/api"
import { appendRunNote, rememberNoteAuthor, savedNoteAuthor } from "@/lib/run-actions"
import { notifyLogbookChanged, type LogbookType } from "@/lib/logbook"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { MessageSquarePlus } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Separator } from "@/components/ui/separator"
import { Textarea } from "@/components/ui/textarea"
import { useToast } from "@/components/ui/use-toast"
import { cn } from "@/lib/utils"
import { useAccount } from "@/hooks/use-account"

type EditorMode = "write" | "split" | "preview"

interface RunNotesEditorProps {
  runNumber: number
  notes: string | null
  onSaved: (notes: string) => void
}

const EMPTY_NOTE = `## Run notes

Add observations, interventions, beam conditions, anomalies, and anything else needed to interpret this run later.
`

export function MarkdownPreview({
  value,
  compact = false,
}: {
  value: string
  compact?: boolean
}) {
  if (!value.trim()) {
    if (compact) {
      return <p className="text-sm text-muted-foreground">No notes</p>
    }
    return (
      <div className="flex min-h-72 items-center justify-center rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">
        Nothing to preview
      </div>
    )
  }

  return (
    <div className={cn(!compact && "min-h-72 rounded-lg border bg-background p-5")}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          h1: ({ children }) => <h1 className="mb-4 mt-6 text-2xl font-bold first:mt-0">{children}</h1>,
          h2: ({ children }) => <h2 className="mb-3 mt-6 text-xl font-semibold first:mt-0">{children}</h2>,
          h3: ({ children }) => <h3 className="mb-2 mt-5 text-base font-semibold">{children}</h3>,
          p: ({ children }) => <p className="my-3 text-sm leading-7">{children}</p>,
          ul: ({ children }) => <ul className="my-3 list-disc space-y-1 pl-6 text-sm">{children}</ul>,
          ol: ({ children }) => <ol className="my-3 list-decimal space-y-1 pl-6 text-sm">{children}</ol>,
          li: ({ children }) => <li className="leading-6">{children}</li>,
          blockquote: ({ children }) => (
            <blockquote className="my-4 border-l-2 border-primary/50 bg-muted/40 px-4 py-1 text-muted-foreground">
              {children}
            </blockquote>
          ),
          a: ({ href, children }) => (
            <a
              href={href}
              target="_blank"
              rel="noreferrer"
              className="font-medium text-primary underline underline-offset-4"
            >
              {children}
            </a>
          ),
          code: ({ children, className }) => (
            <code className={cn("rounded bg-muted px-1.5 py-0.5 font-mono text-xs", className)}>
              {children}
            </code>
          ),
          pre: ({ children }) => (
            <pre className="my-4 overflow-auto rounded-lg border bg-muted/60 p-4 text-xs leading-6">
              {children}
            </pre>
          ),
          hr: () => <Separator className="my-6" />,
          table: ({ children }) => (
            <div className="my-4 overflow-auto rounded-lg border">
              <table className="w-full text-sm break-normal [overflow-wrap:normal]">{children}</table>
            </div>
          ),
          th: ({ children }) => <th className="whitespace-nowrap border-b bg-muted/50 px-3 py-2 text-left font-semibold">{children}</th>,
          td: ({ children }) => <td className="border-b px-3 py-2 align-top">{children}</td>,
        }}
      >
        {value}
      </ReactMarkdown>
    </div>
  )
}

export function RunNotesEditor({ runNumber, notes, onSaved }: RunNotesEditorProps) {
  const initialValue = notes ?? ""
  const [draft, setDraft] = useState(initialValue)
  const [savedValue, setSavedValue] = useState(initialValue)
  const [mode, setMode] = useState<EditorMode>("split")
  const [saving, setSaving] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const { toast } = useToast()
  // A viewer reads the notes; writing them is an operator's.
  const readOnly = !useAccount().canOperate
  // A viewer reads the notes: no editor, toolbar or template.
  const view: EditorMode = readOnly ? "preview" : mode

  useEffect(() => {
    const next = notes ?? ""
    setDraft(next)
    setSavedValue(next)
  }, [runNumber, notes])

  const dirty = draft !== savedValue

  useEffect(() => {
    if (!dirty) return
    const warnBeforeLeaving = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ""
    }
    window.addEventListener("beforeunload", warnBeforeLeaving)
    return () => window.removeEventListener("beforeunload", warnBeforeLeaving)
  }, [dirty])

  const restoreSelection = (start: number, end: number) => {
    requestAnimationFrame(() => {
      textareaRef.current?.focus()
      textareaRef.current?.setSelectionRange(start, end)
    })
  }

  const wrapSelection = (before: string, after: string, fallback: string) => {
    const textarea = textareaRef.current
    if (!textarea) return
    const start = textarea.selectionStart
    const end = textarea.selectionEnd
    const selected = draft.slice(start, end) || fallback
    const next = `${draft.slice(0, start)}${before}${selected}${after}${draft.slice(end)}`
    setDraft(next)
    restoreSelection(start + before.length, start + before.length + selected.length)
  }

  const prefixLines = (prefix: string) => {
    const textarea = textareaRef.current
    if (!textarea) return
    const start = textarea.selectionStart
    const end = textarea.selectionEnd
    const lineStart = draft.lastIndexOf("\n", start - 1) + 1
    const lineEndIndex = draft.indexOf("\n", end)
    const lineEnd = lineEndIndex === -1 ? draft.length : lineEndIndex
    const block = draft
      .slice(lineStart, lineEnd)
      .split("\n")
      .map((line) => `${prefix}${line}`)
      .join("\n")
    setDraft(`${draft.slice(0, lineStart)}${block}${draft.slice(lineEnd)}`)
    restoreSelection(lineStart, lineStart + block.length)
  }

  const save = async () => {
    setSaving(true)
    try {
      const saved = await updateRunNotes(runNumber, draft, savedValue)
      setDraft(saved.notes)
      setSavedValue(saved.notes)
      onSaved(saved.notes)
      toast({
        title: "Notes saved",
        description: saved.merged
          ? "Notes added meanwhile were kept below yours."
          : undefined,
      })
    } catch (error: any) {
      const conflict = error?.response?.status === 409
      toast({
        title: "Notes not saved",
        description: conflict
          ? "Someone else changed them. Copy your draft, reload, and add it again."
          : `${error?.response?.data?.message ?? "No answer from the server."} Your draft is still here.`,
        variant: "destructive",
      })
    } finally {
      setSaving(false)
    }
  }

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (!(event.metaKey || event.ctrlKey)) return
    if (event.key.toLowerCase() === "b") {
      event.preventDefault()
      wrapSelection("**", "**", "bold text")
    }
    if (event.key.toLowerCase() === "i") {
      event.preventDefault()
      wrapSelection("_", "_", "italic text")
    }
    if (event.key.toLowerCase() === "s") {
      event.preventDefault()
      if (dirty && !saving) save()
    }
  }

  const toolbar = [
    { label: "Bold", icon: Bold, action: () => wrapSelection("**", "**", "bold text") },
    { label: "Italic", icon: Italic, action: () => wrapSelection("_", "_", "italic text") },
    { label: "Heading", icon: Heading2, action: () => prefixLines("## ") },
    { label: "Bulleted list", icon: List, action: () => prefixLines("- ") },
    { label: "Numbered list", icon: ListOrdered, action: () => prefixLines("1. ") },
    { label: "Quote", icon: MessageSquareQuote, action: () => prefixLines("> ") },
    { label: "Link", icon: Link2, action: () => wrapSelection("[", "](https://)", "link text") },
    { label: "Inline code", icon: Code2, action: () => wrapSelection("`", "`", "code") },
  ]

  return (
    <Card className="overflow-hidden">
      <CardHeader className="border-b bg-muted/20 pb-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <CardTitle>Run notes</CardTitle>
          </div>
          {!readOnly && <div className="flex items-center rounded-lg border bg-background p-1">
            {([
              ["write", Pencil, "Write"],
              ["split", Columns2, "Split"],
              ["preview", Eye, "Preview"],
            ] as const).map(([value, Icon, label]) => (
              <Button
                key={value}
                type="button"
                size="sm"
                variant={mode === value ? "secondary" : "ghost"}
                className="h-8 gap-1.5 px-2.5"
                onClick={() => setMode(value)}
                aria-label={label}
                title={label}
              >
                <Icon className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">{label}</span>
              </Button>
            ))}
          </div>}
        </div>
      </CardHeader>

      <CardContent className="p-0">
        {view !== "preview" && (
          <div className="flex flex-wrap items-center gap-1 border-b bg-muted/10 px-3 py-2">
            {toolbar.map(({ label, icon: Icon, action }) => (
              <Button
                key={label}
                type="button"
                variant="ghost"
                size="icon"
                className="h-8 w-8"
                title={label}
                aria-label={label}
                onClick={action}
              >
                <Icon className="h-4 w-4" />
              </Button>
            ))}
            <Separator orientation="vertical" className="mx-1 h-6" />
            <span className="ml-auto text-xs tabular-nums text-muted-foreground">
              {draft.length.toLocaleString()} characters
            </span>
          </div>
        )}

        <div
          className={cn(
            "grid",
            view === "split" && "lg:grid-cols-2",
          )}
        >
          {view !== "preview" && (
            <div className={cn("p-4", view === "split" && "border-b lg:border-b-0 lg:border-r")}>
              <Textarea
                ref={textareaRef}
                readOnly={readOnly}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="Markdown"
                spellCheck
                className="min-h-[26rem] resize-y border-0 bg-transparent p-1 font-mono text-sm leading-7 shadow-none focus-visible:ring-0 focus-visible:ring-offset-0"
              />
            </div>
          )}
          {view !== "write" && (
            <div className="bg-muted/10 p-4">
              {!readOnly && <div className="mb-2 text-xs font-semibold text-muted-foreground">
                Preview
              </div>}
              <MarkdownPreview value={draft} />
            </div>
          )}
        </div>

        {!readOnly && <div className="flex flex-wrap items-center gap-3 border-t bg-muted/20 px-4 py-3">
          {!draft && (
            <Button type="button" variant="ghost" size="sm" onClick={() => setDraft(EMPTY_NOTE)}>
              Use notes template
            </Button>
          )}
          <span className={cn("text-xs", dirty ? "text-warning" : "text-muted-foreground")}>
            {dirty ? "Unsaved changes" : "All changes saved"}
          </span>
          <div className="ml-auto flex items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={!dirty || saving}
              onClick={() => setDraft(savedValue)}
            >
              <RotateCcw className="mr-2 h-3.5 w-3.5" />
              Discard
            </Button>
            {!readOnly && <Button type="button" size="sm" disabled={!dirty || saving} onClick={save}>
              <Save className="mr-2 h-3.5 w-3.5" />
              {saving ? "Saving…" : "Save notes"}
            </Button>}
          </div>
        </div>}
      </CardContent>
    </Card>
  )
}

/**
 * The quick entry box, from the Overview and the phone run bar: a few words,
 * signed and timed. While a run is being taken it is, by default, a note of
 * that run ("[14:05 Anna] …" below the run's notes, as it always was); it can
 * instead be a logbook entry of one of the experiment's kinds (a problem, a
 * to-do …), which then refers to the run. With no run (`withoutRun`) it is a
 * logbook entry. Either way it appears in the Logbook timeline.
 */
const RUN_NOTE = "__run_note__"

export function QuickNoteButton({ runNumber: liveRun, className, compact = false, withoutRun = false, label = "Add note", hidden = false }: {
  runNumber: number | null
  /** No button (the run ended), but an open dialog stays until it is closed. */
  hidden?: boolean
  className?: string
  /** Icon only (the phone run bar has no room for the words). */
  compact?: boolean
  /** Offered also when no run is being taken: the entry is then about no run. */
  withoutRun?: boolean
  label?: string
}) {
  const { toast } = useToast()
  const [open, setOpen] = useState(false)
  const [text, setText] = useState("")
  const [author, setAuthor] = useState("")
  const [saving, setSaving] = useState(false)
  const [kind, setKind] = useState(RUN_NOTE)
  const [types, setTypes] = useState<LogbookType[]>([])
  // The run the note is about is the one going when the dialog opened: a run
  // that stops (or the next that starts) meanwhile does not take the note.
  const [openedFor, setOpenedFor] = useState<number | null>(null)
  const runNumber = open ? openedFor : liveRun

  // The note is signed with the account's name; on a shared shift account a
  // typed name, remembered in this browser, signs it (the account is kept).
  const [account, setAccount] = useState("")
  useEffect(() => {
    if (!open) return
    setAuthor(savedNoteAuthor())
    getMe().then((me) => {
      setAccount(me.username || "")
      // A personal account signs as itself unless a name was typed before.
      setAuthor((a) => a || me.username || "")
    }).catch(() => {})
    getLogbookTypes().then((s) => setTypes(s.types)).catch(() => setTypes([]))
  }, [open])
  // A run note needs a run; without one the first kind of entry is offered.
  useEffect(() => {
    if (!open) return
    if (runNumber === null && kind === RUN_NOTE && types.length) setKind(types[0].value)
    if (runNumber !== null && kind !== RUN_NOTE && !types.some((t) => t.value === kind)) setKind(RUN_NOTE)
  }, [open, runNumber, kind, types])

  if (!open && (hidden || (runNumber === null && !withoutRun))) return null

  const asRunNote = kind === RUN_NOTE && runNumber !== null
  const ready = !!text.trim() && !!author.trim() && (asRunNote || types.some((t) => t.value === kind))

  const save = async () => {
    // Also from Ctrl+Enter: one save at a time, or the note is added twice.
    if (!ready || saving) return
    setSaving(true)
    try {
      if (asRunNote) {
        await appendRunNote(runNumber!, text, author)
        toast({ title: `Note added to run ${runNumber}` })
      } else {
        rememberNoteAuthor(author)
        await createLogEntry({ type: kind, text: text.trim(), run_number: runNumber, signed: author.trim() })
        toast({ title: "Added to the logbook" })
      }
      notifyLogbookChanged()
      setText("")
      setOpen(false)
    } catch (e: any) {
      toast({ title: "Not saved", description: e?.response?.data?.message ?? e?.message ?? String(e), variant: "destructive" })
    } finally {
      setSaving(false)
    }
  }

  const title = runNumber !== null ? `Note for run ${runNumber}` : "Logbook entry"
  return (
    <>
      {!hidden && (
        <Button type="button" variant="outline" size={compact ? "icon" : "sm"} className={className}
                onClick={() => { setOpenedFor(liveRun); setOpen(true) }} aria-label={title} title={title}>
          <MessageSquarePlus className={cn("h-4 w-4", !compact && "mr-1.5")} />
          {!compact && label}
        </Button>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="pr-8">{runNumber !== null ? `Note for run ${runNumber}` : "Quick logbook entry"}</DialogTitle>
            <DialogDescription>
              {asRunNote ? "Added to the run notes with the time and your name."
                         : "Added to the Logbook with the time and your name."}
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="quick-note-text">Note</Label>
              <Textarea id="quick-note-text" value={text} onChange={(e) => setText(e.target.value)} rows={4}
                        placeholder="Beam retuned, current back to 80 µA"
                        onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) void save() }} />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="quick-note-kind">Kept as</Label>
              <select id="quick-note-kind" value={kind} onChange={(e) => setKind(e.target.value)}
                      className="flex h-9 w-full rounded-md border border-input bg-background px-2 text-sm pointer-coarse:min-h-11 sm:max-w-xs">
                {runNumber !== null && <option value={RUN_NOTE}>Note of run {runNumber}</option>}
                {types.map((t) => <option key={t.value} value={t.value}>Logbook entry: {t.label}</option>)}
              </select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="quick-note-author">Your name</Label>
              <Input id="quick-note-author" value={author} onChange={(e) => setAuthor(e.target.value)}
                     autoComplete="name" placeholder={account || "Anna"} maxLength={40}
                     aria-describedby="quick-note-author-hint" className="sm:max-w-xs" required />
              <p id="quick-note-author-hint" className="text-xs text-muted-foreground">
                On a shared account, type your own. The account is recorded too.
              </p>
            </div>
          </div>
          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button onClick={() => void save()} disabled={saving || !ready}>
              <Save className="mr-1.5 h-4 w-4" />{saving ? "Saving…" : asRunNote ? "Add note" : "Add to logbook"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
