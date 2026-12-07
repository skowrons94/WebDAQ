"use client"

import { useState } from "react"
import ReactMarkdown from "react-markdown"
import remarkGfm from "remark-gfm"

import { cn } from "@/lib/utils"

/**
 * The text of a logbook entry or a run note: plain text with light Markdown
 * (paragraphs, lists, bold, code, links, tables). Raw HTML in the text is
 * shown as text, never run, and a picture address is shown as a link: a
 * picture belongs in the attachments, not fetched from somewhere else by
 * every reader's browser. Line breaks are kept as typed.
 */
/** Lines shown of a long text before "Show all" (`collapse`). */
export const COLLAPSED_LINES = 40

export function EntryText({ value, className, collapse = false }: {
  value: string
  className?: string
  /** A long text shows its first lines and a "Show all" button (the timeline). */
  collapse?: boolean
}) {
  const [open, setOpen] = useState(false)
  if (!value.trim()) return null
  const lines = value.split("\n")
  const cut = collapse && !open && (lines.length > COLLAPSED_LINES || value.length > 6000)
  const shown = cut ? lines.slice(0, COLLAPSED_LINES).join("\n").slice(0, 6000) : value
  return (
    <div className={cn("min-w-0 break-words text-sm leading-6 [overflow-wrap:anywhere]", className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          h1: ({ children }) => <p className="mb-1 mt-3 text-base font-semibold first:mt-0">{children}</p>,
          h2: ({ children }) => <p className="mb-1 mt-3 text-base font-semibold first:mt-0">{children}</p>,
          h3: ({ children }) => <p className="mb-1 mt-2 font-semibold first:mt-0">{children}</p>,
          h4: ({ children }) => <p className="mb-1 mt-2 font-semibold first:mt-0">{children}</p>,
          p: ({ children }) => <p className="my-1.5 whitespace-pre-line first:mt-0 last:mb-0">{children}</p>,
          ul: ({ children }) => <ul className="my-1.5 list-disc space-y-0.5 pl-5">{children}</ul>,
          ol: ({ children }) => <ol className="my-1.5 list-decimal space-y-0.5 pl-5">{children}</ol>,
          blockquote: ({ children }) => (
            <blockquote className="my-2 border-l-2 border-primary/50 pl-3 text-muted-foreground">{children}</blockquote>
          ),
          a: ({ href, children }) => (
            <a href={href} target="_blank" rel="noreferrer noopener"
               className="font-medium text-primary underline underline-offset-2">{children}</a>
          ),
          img: ({ src, alt }) => (
            <a href={typeof src === "string" ? src : undefined} target="_blank" rel="noreferrer noopener"
               className="font-medium text-primary underline underline-offset-2">{alt || "picture"}</a>
          ),
          code: ({ children }) => (
            <code className="rounded bg-muted px-1 py-0.5 font-mono text-[0.8rem]">{children}</code>
          ),
          pre: ({ children }) => (
            <pre className="my-2 overflow-x-auto rounded-md border bg-muted/60 p-2 text-xs leading-5 [&_code]:bg-transparent [&_code]:p-0">
              {children}
            </pre>
          ),
          hr: () => <hr className="my-3 border-border" />,
          table: ({ children }) => (
            <div className="my-2 overflow-x-auto rounded-md border">
              <table className="w-full text-sm break-normal [overflow-wrap:normal]">{children}</table>
            </div>
          ),
          // The column's alignment from the table's |---:| line (numbers to the right).
          th: ({ children, style }) => <th style={style} className="whitespace-nowrap border-b bg-muted/50 px-2 py-1 text-left font-semibold">{children}</th>,
          td: ({ children, style }) => <td style={style} className="border-b px-2 py-1 align-top tabular-nums">{children}</td>,
        }}
      >
        {shown}
      </ReactMarkdown>
      {cut && (
        <button type="button" onClick={() => setOpen(true)}
                className="mt-1 text-xs font-medium text-primary underline underline-offset-2">
          Show all ({lines.length} lines)
        </button>
      )}
    </div>
  )
}
