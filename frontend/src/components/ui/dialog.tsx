"use client"

import * as React from "react"
import * as DialogPrimitive from "@radix-ui/react-dialog"
import { X } from "lucide-react"

import { cn } from "@/lib/utils"

const Dialog = DialogPrimitive.Root

const DialogTrigger = DialogPrimitive.Trigger

const DialogPortal = DialogPrimitive.Portal

const DialogClose = DialogPrimitive.Close

/** Remembers what had the focus as a dialog opens (call from onOpenAutoFocus,
 *  which runs before the focus moves into the dialog). */
export function rememberOpener(opener: React.MutableRefObject<HTMLElement | null>) {
  if (typeof document === 'undefined') return
  const active = document.activeElement
  opener.current = active instanceof HTMLElement && active !== document.body ? active : null
}

const FOCUS_FALLBACK = ['main h1', 'main h2', 'h1', 'main']

/**
 * Focus back to what opened the dialog. Radix does this only for its own
 * Trigger; most dialogs here open from their own state (a button, a menu
 * item, a shortcut), and focus then fell to the page body, so a keyboard
 * user started again from the top. A caller's own handler still wins.
 */
export function returnFocus(event: Event, opener: React.MutableRefObject<HTMLElement | null>,
                            own?: (event: Event) => void) {
  own?.(event)
  if (event.defaultPrevented) return
  const element = opener.current
  // Nothing was remembered (Safari does not focus a clicked button): Radix
  // returns the focus to its own Trigger, where there is one.
  if (!element) return
  if (element.isConnected && !element.hasAttribute('disabled')) {
    event.preventDefault()
    element.focus({ preventScroll: true })
    return
  }
  // The opener is gone (the Stop button once the run stopped, a row that was
  // re-drawn): the page's own heading takes the focus, not the body, so a
  // keyboard user goes on from where they were. In this order: one
  // querySelector with a list answers the first in the page, i.e. <main>.
  let fallback: HTMLElement | null = null
  if (typeof document !== 'undefined') {
    for (const selector of FOCUS_FALLBACK) {
      fallback = document.querySelector<HTMLElement>(selector)
      if (fallback) break
    }
  }
  if (fallback) {
    event.preventDefault()
    if (!fallback.hasAttribute('tabindex')) fallback.setAttribute('tabindex', '-1')
    fallback.focus({ preventScroll: true })
  }
}

const DialogOverlay = React.forwardRef<
  React.ElementRef<typeof DialogPrimitive.Overlay>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Overlay>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Overlay
    ref={ref}
    className={cn(
      "fixed inset-0 z-50 bg-black/80  data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0",
      className
    )}
    {...props}
  />
))
DialogOverlay.displayName = DialogPrimitive.Overlay.displayName

const DialogContent = React.forwardRef<
  React.ElementRef<typeof DialogPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content>
>(({ className, children, onOpenAutoFocus, onCloseAutoFocus, ...props }, ref) => {
  const opener = React.useRef<HTMLElement | null>(null)
  return (
  <DialogPortal>
    <DialogOverlay />
    <DialogPrimitive.Content
      ref={ref}
      onCloseAutoFocus={(event) => returnFocus(event, opener, onCloseAutoFocus)}
      // On a touch screen, focusing the first text field pops the keyboard
      // up over half the dialog before anyone asked to type: the dialog itself
      // takes the focus there instead. With a keyboard and mouse the first
      // field is focused as usual.
      onOpenAutoFocus={(event) => {
        rememberOpener(opener)
        onOpenAutoFocus?.(event)
        if (event.defaultPrevented) return
        if (typeof window !== 'undefined' && window.matchMedia?.('(pointer: coarse)').matches) {
          event.preventDefault()
          ;(event.currentTarget as HTMLElement | null)?.focus?.({ preventScroll: true })
        }
      }}
      // The dialog takes the focus itself on a touch screen (above): no
      // outline round the whole box for that, its controls show their own.
      tabIndex={-1}
      // One column no wider than the box: an implicit grid track takes the
      // width of its widest child (a table, a plot), which pushed the content
      // past the dialog's edge on a phone.
      className={cn(
        "focus:outline-none fixed left-[50%] top-[50%] z-50 grid grid-cols-[minmax(0,1fr)] max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg overflow-y-auto translate-x-[-50%] translate-y-[-50%] gap-4 border bg-background p-6 shadow-lg duration-200 data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:zoom-out-95 data-[state=open]:zoom-in-95 data-[state=closed]:slide-out-to-left-1/2 data-[state=closed]:slide-out-to-top-[48%] data-[state=open]:slide-in-from-left-1/2 data-[state=open]:slide-in-from-top-[48%] rounded-lg",
        className
      )}
      {...props}
    >
      {children}
      {/* A 44 px target on a phone (the 16 px icon alone is too small to hit),
          a little smaller with a mouse; the icon stays centred in it. */}
      <DialogPrimitive.Close className="absolute right-1.5 top-1.5 inline-flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground opacity-80 ring-offset-background transition-opacity hover:bg-accent hover:opacity-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:pointer-events-none sm:right-2.5 sm:top-2.5 sm:h-9 sm:w-9">
        <X className="h-4 w-4" />
        <span className="sr-only">Close</span>
      </DialogPrimitive.Close>
    </DialogPrimitive.Content>
  </DialogPortal>
  )
})
DialogContent.displayName = DialogPrimitive.Content.displayName

const DialogHeader = ({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) => (
  <div
    className={cn(
      // pr-8: the title must not run under the close button.
      "flex flex-col space-y-1.5 px-8 text-center sm:px-0 sm:pr-8 sm:text-left",
      className
    )}
    {...props}
  />
)
DialogHeader.displayName = "DialogHeader"

const DialogFooter = ({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) => (
  <div
    className={cn(
      "flex flex-col-reverse sm:flex-row sm:justify-end sm:space-x-2",
      className
    )}
    {...props}
  />
)
DialogFooter.displayName = "DialogFooter"

const DialogTitle = React.forwardRef<
  React.ElementRef<typeof DialogPrimitive.Title>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Title>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Title
    ref={ref}
    className={cn(
      "text-lg font-semibold leading-none tracking-tight",
      className
    )}
    {...props}
  />
))
DialogTitle.displayName = DialogPrimitive.Title.displayName

const DialogDescription = React.forwardRef<
  React.ElementRef<typeof DialogPrimitive.Description>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Description>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Description
    ref={ref}
    className={cn("text-sm text-muted-foreground", className)}
    {...props}
  />
))
DialogDescription.displayName = DialogPrimitive.Description.displayName

export {
  Dialog,
  DialogPortal,
  DialogOverlay,
  DialogClose,
  DialogTrigger,
  DialogContent,
  DialogHeader,
  DialogFooter,
  DialogTitle,
  DialogDescription,
}
