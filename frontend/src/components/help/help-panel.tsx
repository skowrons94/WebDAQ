'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { CircleHelp, Loader2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetDescription, SheetTitle } from '@/components/ui/sheet'
import { cn } from '@/lib/utils'
import { helpHref, parseTarget, sectionMarkdown } from '@/lib/help'
import { HelpMarkdown } from '@/components/help/help-markdown'
import { useChapter } from '@/components/help/use-help'

/**
 * The small "?" next to a page's or a section's name: opens the part of the
 * manual that is about it in a panel at the side, so the reader keeps the
 * page they are working on. `target` is "chapter#anchor" (lib/help-map.json).
 */
export function HelpButton({ target, about, className, label }: {
  target: string
  /** What the help is about, for the button's name: "Backups". */
  about?: string
  className?: string
  /** Words next to the icon (the phone menu has room for them). */
  label?: string
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button
        type="button"
        variant={label ? 'outline' : 'ghost'}
        size={label ? 'default' : 'icon'}
        className={cn(label ? 'justify-start' : 'h-8 w-8 shrink-0 text-muted-foreground hover:text-foreground', className)}
        aria-label={label ? undefined : about ? `Help: ${about}` : 'Help for this page'}
        title={label ? undefined : about ? `Help: ${about}` : 'Help for this page'}
        data-help-target={target}
        onClick={() => setOpen(true)}
      >
        <CircleHelp className={label ? 'mr-2 h-4 w-4' : 'h-4 w-4'} aria-hidden="true" />
        {label}
      </Button>
      {open && <HelpPanel target={target} open={open} onOpenChange={setOpen} />}
    </>
  )
}

function HelpPanel({ target, open, onOpenChange }: { target: string; open: boolean; onOpenChange: (open: boolean) => void }) {
  // Links inside the panel move the panel, not the page behind it.
  const [place, setPlace] = useState(() => parseTarget(target))
  useEffect(() => { setPlace(parseTarget(target)) }, [target])
  const markdown = useChapter(place.doc)
  const body = useRef<HTMLDivElement>(null)
  useEffect(() => { body.current?.scrollTo({ top: 0 }) }, [place])

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      {/* The panel takes the focus, not its first link: a focused link's ring
          was drawn over the characters around it ("(", ","), and reading is
          what the panel is for. Tab still reaches every link. */}
      <SheetContent side="right" className="flex w-full flex-col gap-0 p-0 focus:outline-none sm:max-w-lg" tabIndex={-1}
                    onOpenAutoFocus={(event) => { event.preventDefault(); (event.currentTarget as HTMLElement | null)?.focus?.({ preventScroll: true }) }}>
        <div className="border-b px-5 py-4 pr-12">
          <SheetTitle className="text-base">Help</SheetTitle>
          <SheetDescription className="text-xs">
            <Link href={helpHref(place.doc, place.anchor)} onClick={() => onOpenChange(false)}
                  className="font-medium text-primary underline underline-offset-2">
              Open in Help
            </Link>
          </SheetDescription>
        </div>
        <div ref={body} className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {markdown === null && (
            <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading…</p>
          )}
          {markdown === false && (
            <p className="text-sm text-muted-foreground">
              This part of the manual is missing. Rebuild
              with <code className="font-mono">npm run build:static</code> from a checkout with <code className="font-mono">doc</code>.
            </p>
          )}
          {typeof markdown === 'string' && (
            <HelpMarkdown
              compact
              doc={place.doc}
              markdown={sectionMarkdown(markdown, place.anchor)}
              onNavigate={(doc, anchor) => setPlace({ doc, anchor })}
            />
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}
