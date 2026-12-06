'use client'

import { useEffect } from 'react'
import Link from 'next/link'
import { AlertOctagon, AlertTriangle, BellOff, Info } from 'lucide-react'

import { useAlarms } from '@/hooks/use-alarms'
import { alarmHideKey, alarmsToAnnounce, headerSummary, muteWords, worstSeverity } from '@/lib/alarm-rules'
import { useHidden } from '@/store/snooze-store'
import {
  announcedIds, notifyWanted, playAlarmSound, rememberAnnounced, showNotification, soundWanted,
} from '@/lib/alarm-notify'
import { cn } from '@/lib/utils'

/**
 * The alarms that are on, in the header of every page.
 *
 * Nothing at all when nothing is wrong and nothing is muted — the header is
 * narrow, and an "all quiet" that is always there stops being read. One
 * alarm, and it is a red (or amber) button with the count that leads to the
 * Alerts page; a mute shows as a crossed bell, because "no message arrived"
 * must not be mistaken for "nothing happened".
 *
 * It is also what rings: for a critical alarm that nobody has taken yet, the
 * browser notification and the sound, if this browser was switched on for
 * them on the Alerts page.
 */
export function ActiveAlarms() {
  const { summary } = useAlarms()
  // An alarm this person hid for a while neither counts here nor rings.
  const isHidden = useHidden()
  const alarms = (summary?.active ?? []).filter((a) => !isHidden(alarmHideKey(a)))
  const mute = summary?.mute ?? null

  useEffect(() => {
    if (!summary) return
    const known = announcedIds()
    const fresh = alarmsToAnnounce(summary.active.filter((a) => !isHidden(alarmHideKey(a))), known)
    if (fresh.length === 0) return
    fresh.forEach((alarm) => known.add(alarm.id))
    rememberAnnounced(known)
    // Muted means muted here too.
    if (summary.mute) return
    if (notifyWanted()) {
      for (const alarm of fresh.slice(0, 3)) {
        showNotification(`Critical alarm: ${alarm.title}`, alarm.lines[0] ?? '', `webdaq-alarm-${alarm.id}`)
      }
    }
    if (soundWanted()) playAlarmSound()
  }, [summary])

  if (alarms.length === 0 && !mute) return null

  const worst = worstSeverity(alarms)
  const waiting = alarms.some((a) => a.state === 'active')
  const Icon = worst === 'critical' ? AlertOctagon : worst === 'warning' ? AlertTriangle : Info
  const now = Date.now() / 1000
  const words = [alarms.length ? headerSummary(alarms) : '', muteWords(mute, now)].filter(Boolean).join('. ')

  return (
    <Link
      href="/alerts"
      title={words}
      className={cn(
        'inline-flex h-9 shrink-0 items-center gap-1.5 rounded-md border px-2 text-sm font-semibold',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        alarms.length === 0 ? 'border-border text-muted-foreground hover:bg-muted'
          : !waiting ? 'border-border text-foreground hover:bg-muted'
            : worst === 'critical' ? 'border-transparent bg-destructive text-destructive-foreground hover:bg-destructive/90'
              : worst === 'warning' ? 'border-transparent bg-warning text-warning-foreground hover:bg-warning/90'
                : 'border-border bg-muted text-foreground hover:bg-muted/80',
      )}
    >
      {alarms.length > 0 && (
        <>
          <Icon className="h-4 w-4" aria-hidden="true" />
          <span aria-hidden="true">{alarms.length}</span>
          <span className="hidden font-medium 2xl:inline" aria-hidden="true">
            {alarms.length === 1 ? 'alarm' : 'alarms'}
          </span>
        </>
      )}
      {mute && <BellOff className="h-4 w-4" aria-hidden="true" />}
      <span className="sr-only">{words}</span>
    </Link>
  )
}
