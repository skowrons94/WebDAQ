"use client"

import { useEffect, useState } from "react"
import { Download, Loader2, Paperclip, X } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { getLogAttachment } from "@/lib/api"
import { formatBytes, type LogAttachment } from "@/lib/logbook"

function save(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement("a")
  link.href = url
  link.download = name
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

/**
 * One file attached to an entry. It is fetched with the session (a plain
 * link would carry no login) and shown from an object URL: a picture as a
 * thumbnail that opens full size, anything else as a download.
 */
export function AttachmentView({ entryId, attachment, onRemove }: {
  entryId: string
  attachment: LogAttachment
  /** Shown as a small remove button where the reader may change the entry. */
  onRemove?: () => void
}) {
  const [url, setUrl] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!attachment.image) return
    let made: string | null = null
    let cancelled = false
    getLogAttachment(entryId, attachment.name)
      .then((blob) => {
        if (cancelled) return
        made = URL.createObjectURL(blob)
        setUrl(made)
      })
      .catch(() => { if (!cancelled) setFailed(true) })
    return () => {
      cancelled = true
      if (made) URL.revokeObjectURL(made)
    }
  }, [entryId, attachment.name, attachment.image])

  const download = async () => {
    setBusy(true)
    try {
      save(await getLogAttachment(entryId, attachment.name), attachment.name)
    } catch {
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }

  const remove = onRemove && (
    <button type="button" onClick={onRemove} aria-label={`Remove ${attachment.name}`} title="Remove this attachment"
            className="absolute -right-2 -top-2 rounded-full border bg-background p-1 text-muted-foreground shadow-sm hover:text-destructive focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
      <X className="h-3.5 w-3.5" />
    </button>
  )

  if (attachment.image && !failed) {
    return (
      <div className="relative">
        <button type="button" onClick={() => url && setOpen(true)} title={`${attachment.name} — open full size`}
                className="block overflow-hidden rounded-md border bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          {url ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img src={url} alt={attachment.name} className="h-28 w-auto max-w-[min(16rem,70vw)] object-cover" />
          ) : (
            <span className="flex h-28 w-28 items-center justify-center text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
            </span>
          )}
        </button>
        {remove}
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogContent className="max-h-[95vh] w-[calc(100%-1rem)] max-w-5xl overflow-auto">
            <DialogHeader>
              <DialogTitle className="break-all pr-8 text-sm">{attachment.name}</DialogTitle>
              <DialogDescription>
                {formatBytes(attachment.size)}
                {attachment.added_by ? ` · attached by ${attachment.added_by}` : ""}
              </DialogDescription>
            </DialogHeader>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            {url && <img src={url} alt={attachment.name} className="mx-auto max-w-full rounded-md border" />}
            <div>
              <Button variant="outline" size="sm" onClick={download} disabled={busy}>
                <Download className="mr-1.5 h-3.5 w-3.5" />Download
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      </div>
    )
  }

  return (
    <div className="relative">
      <Button type="button" variant="outline" size="sm" onClick={download} disabled={busy}
              className="h-auto max-w-[min(20rem,80vw)] justify-start gap-1.5 whitespace-normal py-1.5 text-left pointer-coarse:min-h-11"
              title={`Download ${attachment.name}`}>
        {busy ? <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" /> : <Paperclip className="h-3.5 w-3.5 shrink-0" />}
        <span className="min-w-0 break-all">{attachment.name}</span>
        <span className="shrink-0 text-xs text-muted-foreground">
          {failed ? "could not be read" : formatBytes(attachment.size)}
        </span>
      </Button>
      {remove}
    </div>
  )
}
