'use client'

import Link from 'next/link'

import { cn } from '@/lib/utils'
import useAuthStore from '@/store/auth-store'
import { headerProblem } from '@/lib/diagnostics'
import { useSystemHealth } from '@/store/system-health-store'
import { useServerLink } from '@/store/server-link-store'

/**
 * Whether the DAQ server answers, and whether its own checks found something
 * wrong: a dot and a few words, nothing to press.
 *
 * The server runs as a service on the DAQ computer; the pages neither start
 * nor stop it. With a session the indicator leads to the System page, which
 * says what the server checks about itself (and where an administrator can
 * restart it). On the login page it only says whether the server is there.
 *
 * `showLabel`: always show the words next to the dot (the menu sheet and the
 * login page have room; the header shows them from 2xl up).
 *
 * The state comes from the one probe every page shares
 * (store/server-link-store.ts, mounted by ServerGate); the checks from the
 * layout's poll once a minute (store/system-health-store.ts).
 */
export function ServerStatus({ showLabel = false }: { showLabel?: boolean } = {}) {
  const status = useServerLink((s) => s.link.status)
  const directory = useServerLink((s) => s.directory)
  const testMode = useServerLink((s) => s.testMode)
  const token = useAuthStore((s) => s.token)
  const health = useSystemHealth((s) => s.summary)
  const connected = status === 'connected'
  const problem = connected ? headerProblem(health) : null

  const dot = status === 'unknown'
    ? 'bg-gray-400'
    : connected && !problem
      ? 'bg-success shadow-[0_0_6px_2px_rgba(34,197,94,0.4)]'
      : 'bg-destructive shadow-[0_0_6px_2px_rgba(239,68,68,0.4)]'
  const label = status === 'unknown'
    ? 'Checking the DAQ server…'
    : !connected
      ? 'DAQ server not answering'
      : problem ? `DAQ server connected · ${problem.text}` : 'DAQ server connected'
  const title = problem
    ? `${label}\n${problem.titles}`
    : connected && directory ? `${label} — ${directory}${testMode ? ' (test mode)' : ''}` : label

  const content = (
    <>
      <span className={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ${dot}`} aria-hidden="true" />
      {problem && (
        <span data-system-problems className="rounded-full bg-destructive px-1.5 text-[11px] font-semibold leading-4 text-destructive-foreground">
          {health?.bad}
          <span className="sr-only"> {health?.bad === 1 ? 'problem' : 'problems'} on the System page</span>
        </span>
      )}
      <span className={cn('text-xs text-muted-foreground', showLabel ? 'inline' : 'sr-only 2xl:not-sr-only 2xl:inline')}>
        {label}
      </span>
    </>
  )
  const box = 'flex items-center gap-2 rounded px-2 py-1'

  // Without a session there is no System page to lead to.
  if (!token) {
    return <span data-server-status={status} title={title} className={box}>{content}</span>
  }
  return (
    <Link href="/system" data-server-status={status} title={title}
          className={cn(box, 'transition-colors hover:bg-muted')}>
      {content}
    </Link>
  )
}
