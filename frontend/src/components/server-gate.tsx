'use client'

import { useEffect, useRef, useState } from 'react'
import { Loader2, RefreshCw, ServerOff } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { useToast } from '@/components/ui/use-toast'
import { awayFor, restartingAsAsked, secondsToRetry } from '@/lib/reconnect'
import { SERVICE_HELP } from '@/lib/service-commands'
import { probeNow, useServerLink, useServerLinkProbe } from '@/store/server-link-store'
// Sets where the probe asks (the server's address): must be loaded with it.
import '@/lib/api'

/**
 * Shows the page while the DAQ server answers, and one calm full-page state
 * while it does not — instead of pages full of failed requests and toasts.
 *
 * The server runs as a service and comes back by itself; this page waits for
 * it and carries on without a reload and without logging anyone out (a
 * session is not checked, spent or dropped while nothing answers). The page
 * underneath stays as it was: when the same server answers again (the
 * network was away, not the server) what was typed is still there. When a
 * *different* server answers (it was restarted), the page is loaded afresh:
 * what it held belonged to the one before.
 *
 * Around every page: AuthGate has it for the pages with a session, the login
 * page mounts it itself. Everything it shows is shipped with the page, since
 * the server cannot be asked.
 */
export function ServerGate({ children }: { children: React.ReactNode }) {
  useServerLinkProbe()
  const status = useServerLink((s) => s.link.status)
  const generation = useServerLink((s) => s.link.generation)
  const away = status === 'away'
  const { dismiss } = useToast()
  const wasAway = useRef(false)

  // What failed while it was away was said by the state below; the toasts
  // those failures raised are stale the moment the server is back.
  useEffect(() => {
    if (wasAway.current && !away) dismiss()
    wasAway.current = away
  }, [away, dismiss])

  // Set on the element itself: React 18 does not pass `inert` through.
  const page = useRef<HTMLDivElement>(null)
  useEffect(() => { page.current?.toggleAttribute('inert', away) }, [away, generation])

  return (
    <>
      {/* key: a restarted server remounts the page. inert: nothing under the
          cover takes the keyboard. `contents`: no box of its own. */}
      <div key={generation} ref={page} className="contents" aria-hidden={away || undefined}>
        {children}
      </div>
      {away && <ServerAway />}
    </>
  )
}

function ServerAway() {
  const link = useServerLink((s) => s.link)
  const probing = useServerLink((s) => s.probing)
  const [now, setNow] = useState(() => Date.now())
  const heading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 250)
    return () => clearInterval(timer)
  }, [])
  // For a screen reader, and so that Tab starts here and not under the cover.
  useEffect(() => { heading.current?.focus() }, [])

  const restarting = restartingAsAsked(link, now)
  const seconds = secondsToRetry(link, now)
  const since = link.awaySince ? new Date(link.awaySince).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : ''

  return (
    <div
      data-server-away={restarting ? 'restarting' : 'not-answering'}
      className="fixed inset-0 z-[300] overflow-y-auto bg-background"
    >
      <main className="mx-auto grid min-h-full w-full max-w-2xl content-center gap-5 px-4 py-10">
        {restarting
          ? <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" aria-hidden="true" />
          : <ServerOff className="h-8 w-8 text-muted-foreground" aria-hidden="true" />}
        <div className="grid gap-2" role="status" aria-live="polite">
          <h1 ref={heading} tabIndex={-1} className="text-xl font-semibold outline-none">
            {restarting ? 'The DAQ server is restarting' : 'The DAQ server is not answering'}
          </h1>
          <p className="text-sm">
            {restarting
              ? 'It was asked to restart and is back in a few seconds. This page reconnects automatically; you stay logged in.'
              : 'If it runs as a service it restarts by itself — this page reconnects automatically. You stay logged in.'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <p className="flex items-center gap-2 text-sm text-muted-foreground" data-retry>
            {probing || seconds === 0
              ? <><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> Trying now…</>
              : <>Trying again in {seconds} s</>}
          </p>
          {!restarting && (
            <Button variant="outline" size="sm" onClick={probeNow} disabled={probing}>
              <RefreshCw className="mr-1.5 h-4 w-4" aria-hidden="true" />
              Try now
            </Button>
          )}
        </div>
        {since && !restarting && (
          <p className="text-xs text-muted-foreground">
            No answer since {since} ({awayFor(link, now)}).
          </p>
        )}

        {!restarting && (
          <details className="rounded-lg border bg-muted/20 px-4 py-3 text-sm">
            <summary className="cursor-pointer font-medium">What to do on the DAQ computer</summary>
            <p className="mt-3 text-muted-foreground">
              If this page stays like this for more than a minute, the server is stopped or this computer
              cannot reach the DAQ computer (network, VPN). On the DAQ computer:
            </p>
            <div className="mt-3 grid gap-4">
              {SERVICE_HELP.map((help) => (
                <section key={help.system} data-system={help.system}>
                  <h2 className="font-medium">{help.label}</h2>
                  <p className="text-xs text-muted-foreground">{help.where}.</p>
                  <ol className="mt-1.5 grid gap-1.5">
                    {help.steps.map((step) => (
                      <li key={step.command}>
                        <span className="block">{step.what}:</span>
                        <code className="block break-words rounded border bg-background px-2 py-1 font-mono text-xs [overflow-wrap:anywhere]">
                          {step.command}
                        </code>
                      </li>
                    ))}
                  </ol>
                </section>
              ))}
            </div>
            <p className="mt-3 text-xs text-muted-foreground">
              A run that was going when the server stopped is closed properly when it starts again; its data are kept.
            </p>
          </details>
        )}
      </main>
    </div>
  )
}
