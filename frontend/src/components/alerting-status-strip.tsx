'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { BellOff, ChevronRight, MailWarning, Wrench } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { useAlertingHealth } from '@/hooks/use-alerting-health'
import { useNotificationReminderDismissal } from '@/hooks/use-notification-reminder-dismissal'
import { getAlertEventSummary } from '@/lib/api'

const SUMMARY_POLL_MS = 30_000

/**
 * The overview's notes above the run. Two weights, never mixed:
 *  - an operational fault (a subsystem Troubleshoot says needs attention, an
 *    alert that a configured destination did not deliver) is a coloured line
 *    that stays until fixed, and says where to act;
 *  - optional setup (no alert destination) is one quiet line that can be
 *    dismissed, and stays dismissed in this browser for this experiment.
 */
export function AlertingStatusStrip() {
  const { problems, attention, destinations } = useAlertingHealth()
  const { canDismiss, dismissed, dismiss } = useNotificationReminderDismissal('overview')
  const problem = problems[0]
  const showProblem = problem && !(problem.isSetupReminder && dismissed)

  // Alerts that a configured destination did not deliver: a fault of its own.
  // With no destination at all, the setup line above already says why.
  const [undelivered, setUndelivered] = useState(0)
  useEffect(() => {
    let alive = true
    const poll = () => getAlertEventSummary().then((s) => { if (alive) setUndelivered(s?.undelivered ?? 0) }).catch(() => {})
    poll()
    const id = setInterval(poll, SUMMARY_POLL_MS)
    return () => { alive = false; clearInterval(id) }
  }, [])
  const deliveryFault = destinations.length > 0 && undelivered > 0

  if (!showProblem && attention.length === 0 && !deliveryFault) return null

  const fault = 'flex min-h-11 items-center gap-2 rounded-md border border-warning/60 bg-warning/10 px-3 py-2 text-sm hover:bg-warning/15'
  return (
    <div className="grid gap-2" role="status" aria-label="Things to know">
      {attention.length > 0 && (
        <Link href="/troubleshoot" className={fault}>
          <Wrench className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="font-medium">{attention[0].detail}</span>
            {attention.length > 1 && <span className="text-muted-foreground"> (and {attention.length - 1} more)</span>}
          </span>
          <span className="hidden shrink-0 text-xs font-medium sm:inline">Troubleshoot</span>
          <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        </Link>
      )}
      {deliveryFault && (
        <Link href="/alerts" className={fault}>
          <MailWarning className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
          <span className="min-w-0 flex-1 font-medium">
            {undelivered === 1 ? '1 alert was' : `${undelivered} alerts were`} not delivered.
          </span>
          <span className="hidden shrink-0 text-xs font-medium sm:inline">Delivery health</span>
          <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        </Link>
      )}
      {showProblem && (
        <div className="flex flex-wrap items-center gap-x-2 px-1 text-xs text-muted-foreground">
          <BellOff className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{problem.title}.</span>
          <Link href={problem.href} className="underline underline-offset-2 hover:text-foreground">{problem.linkLabel}</Link>
          {problem.isSetupReminder && canDismiss && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 shrink-0 px-2 text-xs"
              aria-label="Dismiss notification setup reminder"
              onClick={dismiss}
            >
              Dismiss
            </Button>
          )}
        </div>
      )}
    </div>
  )
}
