'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { BellOff, ChevronRight, MailWarning, Wrench } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { useAlertingHealth } from '@/hooks/use-alerting-health'
import { useNotificationReminderDismissal } from '@/hooks/use-notification-reminder-dismissal'
import { getAlertEventSummary, getExperimentAccess, listAccounts } from '@/lib/api'
import { useAccount } from '@/hooks/use-account'
import { UserPlus } from 'lucide-react'
import { HideMenu } from '@/components/hide-menu'
import { useHidden, useSnoozeStore } from '@/store/snooze-store'

const SUMMARY_POLL_MS = 30_000

/**
 * The overview's notes above the run. Two weights, never mixed:
 *  - an operational fault (a subsystem Troubleshoot says needs attention, an
 *    alert that a configured destination did not deliver) is a coloured line
 *    that stays until fixed, and says where to act;
 *  - optional setup (no alert destination) is one quiet line that can be
 *    dismissed, and stays dismissed in this browser for this experiment.
 * A fault line can be hidden by a person for a while (1 hour to a week): for
 * them only, and it comes back when the time is up (store/snooze-store.ts).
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
  // People waiting: registrations (installation administrators) and requests
  // to join this experiment (its administrators). A quiet line, with the way there.
  const { role, isInstallationAdmin } = useAccount()
  const [waiting, setWaiting] = useState({ accounts: 0, join: 0 })
  useEffect(() => {
    if (role !== 'admin') return
    let alive = true
    const poll = async () => {
      const [users, access] = await Promise.all([
        isInstallationAdmin ? listAccounts().catch(() => null) : null,
        getExperimentAccess().catch(() => null),
      ])
      if (alive) setWaiting({ accounts: users?.users.filter((u) => u.pending).length ?? 0, join: access?.requests?.length ?? 0 })
    }
    poll()
    const id = setInterval(poll, 60_000)
    return () => { alive = false; clearInterval(id) }
  }, [role, isInstallationAdmin])
  const deliveryFault = destinations.length > 0 && undelivered > 0

  const isHidden = useHidden()
  const showAgain = useSnoozeStore((s) => s.show)
  const shownFaults = attention.filter((a) => !isHidden(`fault:${a.name}`))
  // What this person hid: said in one quiet line, with the way back.
  const hiddenKeys = [
    ...attention.filter((a) => isHidden(`fault:${a.name}`)).map((a) => `fault:${a.name}`),
    ...(deliveryFault && isHidden('fault:delivery') ? ['fault:delivery'] : []),
  ]
  const showFault = shownFaults.length > 0
  const showDelivery = deliveryFault && !isHidden('fault:delivery')

  const showWaiting = waiting.accounts > 0 || waiting.join > 0
  if (!showProblem && !showFault && !showDelivery && !showWaiting && !hiddenKeys.length) return null


  const fault = 'flex min-h-11 items-center gap-2 rounded-md border border-warning/60 bg-warning/10 px-3 py-2 text-sm hover:bg-warning/15'
  return (
    <div className="grid gap-2" role="status" aria-label="Alerts">
      {showFault && (
        <Link href="/troubleshoot" className={fault}>
          <Wrench className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="font-medium">{shownFaults[0].detail}</span>
            {shownFaults.length > 1 && <span className="text-muted-foreground"> (and {shownFaults.length - 1} more)</span>}
          </span>
          <span className="hidden shrink-0 text-xs font-medium sm:inline">Troubleshoot</span>
          <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <HideMenu compact keys={shownFaults.map((a) => `fault:${a.name}`)} what="this warning" />
        </Link>
      )}
      {showDelivery && (
        <Link href="/alerts" className={fault}>
          <MailWarning className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
          <span className="min-w-0 flex-1 font-medium">
            {undelivered === 1 ? '1 alert was' : `${undelivered} alerts were`} not delivered.
          </span>
          <span className="hidden shrink-0 text-xs font-medium sm:inline">Delivery health</span>
          <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <HideMenu compact keys={['fault:delivery']} what="this warning" />
        </Link>
      )}
      {hiddenKeys.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-2 px-1 text-xs text-muted-foreground">
          <span>{hiddenKeys.length === 1 ? '1 warning' : `${hiddenKeys.length} warnings`} hidden by you.</span>
          <button type="button" className="underline underline-offset-2 hover:text-foreground"
                  onClick={() => { for (const k of hiddenKeys) void showAgain(k) }}>Show</button>
        </div>
      )}
      {showWaiting && (
        <div className="flex flex-wrap items-center gap-x-3 px-1 text-xs text-muted-foreground">
          <UserPlus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          {waiting.accounts > 0 && (
            <Link href="/settings?view=users" className="underline underline-offset-2 hover:text-foreground">
              {waiting.accounts === 1 ? '1 new account waits' : `${waiting.accounts} new accounts wait`} for approval
            </Link>
          )}
          {waiting.join > 0 && (
            <Link href="/settings?view=access" className="underline underline-offset-2 hover:text-foreground">
              {waiting.join === 1 ? '1 person asks' : `${waiting.join} people ask`} to join this experiment
            </Link>
          )}
        </div>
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
              aria-label="Dismiss reminder"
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
