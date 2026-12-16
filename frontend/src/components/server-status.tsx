'use client'

import Link from 'next/link'

import { cn } from '@/lib/utils'
import useAuthStore from '@/store/auth-store'
import { headerProblem } from '@/lib/diagnostics'
import { useSystemHealth } from '@/store/system-health-store'
import { useServerLink } from '@/store/server-link-store'

/**
 * Whether the DAQ server answers, and whether its own checks found something
 * wrong: green, red, or grey while not known yet.
 *
 * The server runs as a service on the DAQ computer; the pages neither start
 * nor stop it. In the header the dot stands before the experiment's name, and
 * the experiment menu says what it means and leads to the System page, which
 * says what the server checks about itself. On the login page it only says
 * whether the server is there.
 *
 * The state comes from the one probe every page shares
 * (store/server-link-store.ts, mounted by ServerGate); the checks from the
 * layout's poll once a minute (store/system-health-store.ts).
 */
export function useServerState() {
  const status = useServerLink((s) => s.link.status)
  const directory = useServerLink((s) => s.directory)
  const testMode = useServerLink((s) => s.testMode)
  const health = useSystemHealth((s) => s.summary)
  const connected = status === 'connected'
  const problem = connected ? headerProblem(health) : null
  const label = status === 'unknown'
    ? 'Checking the DAQ server…'
    : !connected ? 'DAQ server not answering' : problem ? problem.text : 'DAQ server connected'
  return {
    status,
    good: connected && !problem,
    label,
    /** Under the label: what is wrong, or where the server works. */
    detail: problem ? problem.titles : connected && directory ? `${directory}${testMode ? ' (test mode)' : ''}` : '',
    dot: status === 'unknown' ? 'bg-muted-foreground/50' : connected && !problem ? 'bg-success' : 'bg-destructive',
  }
}

/** The dot alone; whatever holds it says what it means. */
export function ServerDot({ className }: { className?: string }) {
  const server = useServerState()
  return (
    <span data-server-status={server.status} aria-hidden="true"
          className={cn('inline-block h-2 w-2 shrink-0 rounded-full', server.dot, className)} />
  )
}

/** Dot and words, for the login page: whether the server is there. */
export function ServerStatus() {
  const server = useServerState()
  const token = useAuthStore((s) => s.token)
  const content = (
    <>
      <span className={cn('inline-block h-2 w-2 shrink-0 rounded-full', server.dot)} aria-hidden="true" />
      <span className="text-xs text-muted-foreground">{server.label}</span>
    </>
  )
  const box = 'flex items-center gap-2 rounded px-2 py-1'
  // Without a session there is no System page to lead to.
  if (!token) return <span data-server-status={server.status} className={box}>{content}</span>
  return (
    <Link href="/system" data-server-status={server.status} className={cn(box, 'hover:bg-muted')}>
      {content}
    </Link>
  )
}
