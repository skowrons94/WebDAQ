'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import {
  BellOff, BellRing, Check, ChevronRight, Loader2, Mail, MessageSquare, Send, Volume2, Webhook,
} from 'lucide-react'

import { SeverityBadge } from '@/components/alarms/severity-badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { refreshAlarms } from '@/hooks/use-alarms'
import {
  alarmDuration, alarmStory, muteWords, transportState, transportWords,
  type Alarm,
} from '@/lib/alarm-rules'
import {
  acknowledgeAlarm, getAlarms, muteAlarms, serverMessage, unmuteAlarms, type AlarmList,
} from '@/lib/alarms-api'
import {
  notifySupport, notifyWanted, playAlarmSound, setNotifyWanted, setSoundWanted, soundWanted,
} from '@/lib/alarm-notify'
import { cn } from '@/lib/utils'

const POLL_MS = 10_000

const TRANSPORT_ICONS: Record<string, React.ElementType> = {
  telegram: Send, zulip: MessageSquare, email: Mail, webhook: Webhook,
}

/**
 * The Alerts page's own part: what is wrong now, who has taken it, whether
 * the messages are muted, whether they would arrive at all, and what was
 * wrong before.
 */
export function AlarmCenter() {
  const { toast } = useToast()
  const { canOperate } = useAccount()
  const [data, setData] = useState<AlarmList | null>(null)
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [now, setNow] = useState(() => Date.now() / 1000)

  const load = useCallback(async () => {
    try {
      setData(await getAlarms(100))
      setFailed(false)
    } catch {
      // Keep what was listed: an empty list would say "nothing is wrong".
      setFailed(true)
    }
    setNow(Date.now() / 1000)
  }, [])

  useEffect(() => {
    void load()
    const timer = setInterval(() => { void load() }, POLL_MS)
    return () => clearInterval(timer)
  }, [load])

  async function act(key: string, work: () => Promise<unknown>, done?: string) {
    try {
      setBusy(key)
      await work()
      await load()
      void refreshAlarms()
      if (done) toast({ title: done })
    } catch (error) {
      toast({ title: 'Not done', description: serverMessage(error, 'The DAQ server did not accept it.'),
              variant: 'destructive' })
    } finally {
      setBusy(null)
    }
  }

  if (!data) {
    return (
      <Card className="mb-4">
        <CardContent className="flex items-center justify-center py-12 text-sm text-muted-foreground">
          {failed ? 'The DAQ server could not be reached, so the alarms cannot be shown.'
            : <Loader2 className="h-5 w-5 animate-spin" aria-label="Reading the alarms" />}
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="mb-6 space-y-4">
      {failed && (
        <p role="alert" className="rounded-md border border-warning/60 bg-warning/10 px-3 py-2 text-sm">
          The DAQ server is not answering. What is shown below may be out of date.
        </p>
      )}
      {!data.watching && (
        <Link href="/settings?view=notifications#alerts"
              className="block rounded-md border border-warning/60 bg-warning/10 px-3 py-2 text-sm hover:bg-warning/15">
          <span className="font-medium">Nothing is being watched.</span> No alarm can be raised until the
          watcher is started under Settings → Notifications.
        </Link>
      )}

      <MuteCard data={data} now={now} canOperate={canOperate} busy={busy !== null} act={act} />

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-lg">
            <BellRing className="h-4 w-4" aria-hidden="true" />
            Active alarms
          </CardTitle>
          <CardDescription>
            An alarm stays here until its condition is gone. Acknowledging it says that someone is
            looking after it: its repeats stop, the alarm itself stays.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {data.active.length === 0 ? (
            <p className="rounded-md border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
              No alarm is active.
            </p>
          ) : data.active.map((alarm) => (
            <ActiveAlarm key={alarm.id} alarm={alarm} now={now} canOperate={canOperate}
                         busy={busy !== null}
                         onAcknowledge={(comment) => act(`ack-${alarm.id}`,
                           () => acknowledgeAlarm(alarm.id, comment), 'Alarm acknowledged')} />
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Where the messages go</CardTitle>
          <CardDescription>
            Whether each way of sending is working. A way that keeps failing turns amber here; the
            alarms are raised and listed on this page all the same.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <ul className="grid gap-2 sm:grid-cols-2">
            {Object.keys(data.labels).map((name) => {
              const state = transportState(data.health[name], data.ready[name])
              const Icon = TRANSPORT_ICONS[name] ?? Send
              return (
                <li key={name}
                    className={cn('flex items-start gap-2 rounded-md border px-3 py-2 text-sm',
                      state === 'failing' && 'border-warning/70 bg-warning/10')}>
                  <Icon className={cn('mt-0.5 h-4 w-4 shrink-0',
                    state === 'failing' ? 'text-warning' : state === 'off' ? 'text-muted-foreground/60'
                      : 'text-muted-foreground')} aria-hidden="true" />
                  <span className="min-w-0 flex-1">
                    <span className={cn('font-medium', state === 'off' && 'text-muted-foreground')}>
                      {data.labels[name]}
                    </span>
                    <span className="block break-words text-xs text-muted-foreground">
                      {transportWords(state, data.health[name])}
                      {(data.health[name]?.suppressed ?? 0) > 0
                        && ` ${data.health[name].suppressed} held back by the limit per hour.`}
                    </span>
                  </span>
                </li>
              )
            })}
          </ul>
          <Link href="/settings?view=notifications"
                className="inline-flex items-center gap-1 text-sm font-medium underline-offset-2 hover:underline">
            Rules, recipients and routing: Settings → Notifications
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </CardContent>
      </Card>

      <ThisBrowserCard />

      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Past alarms</CardTitle>
          <CardDescription>
            The alarms that are over, newest first. Every message that was sent is in the history on
            the <Link href="/troubleshoot" className="underline underline-offset-2">Troubleshoot</Link> page.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {data.history.length === 0 ? (
            <p className="rounded-md border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
              No alarm has been raised and cleared yet.
            </p>
          ) : (
            <ul className="divide-y">
              {data.history.map((alarm) => (
                <li key={alarm.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 py-2.5">
                  <SeverityBadge severity={alarm.severity} quiet className="mt-0.5" />
                  <div className="min-w-0 flex-1 basis-56">
                    <p className="text-sm font-medium">
                      {alarm.title}{alarm.subject ? ` (board ${alarm.subject})` : ''}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {capital(alarmStory(alarm, now))}. Lasted {alarmDuration(alarm, now)}
                      {alarm.run_number !== null ? `, run ${alarm.run_number}` : ''}.
                    </p>
                    {alarm.comment && <p className="text-xs text-muted-foreground">Comment: {alarm.comment}</p>}
                    {alarm.action && <p className="text-xs text-muted-foreground">{alarm.action}</p>}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

function ActiveAlarm({ alarm, now, canOperate, busy, onAcknowledge }: {
  alarm: Alarm
  now: number
  canOperate: boolean
  busy: boolean
  onAcknowledge: (comment: string) => void
}) {
  const [asking, setAsking] = useState(false)
  const [comment, setComment] = useState('')
  const taken = alarm.state === 'acknowledged'
  return (
    <div className={cn('rounded-lg border p-3 sm:p-4',
      !taken && alarm.severity === 'critical' && 'border-destructive',
      !taken && alarm.severity === 'warning' && 'border-warning')}>
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <SeverityBadge severity={alarm.severity} quiet={taken} className="mt-0.5" />
        <div className="min-w-0 flex-1 basis-56">
          <p className="font-medium">{alarm.title}{alarm.subject ? ` (board ${alarm.subject})` : ''}</p>
          {alarm.lines.map((line, index) => (
            <p key={index} className="break-words text-sm text-muted-foreground">{line}</p>
          ))}
          <p className="mt-1 text-xs text-muted-foreground">
            {capital(alarmStory(alarm, now))}; on for {alarmDuration(alarm, now)}.
            {alarm.notifications > 1 ? ` Said ${alarm.notifications} times.` : ''}
          </p>
          {alarm.comment && <p className="text-xs text-muted-foreground">Comment: {alarm.comment}</p>}
          {alarm.action && <p className="text-xs font-medium">{alarm.action}</p>}
        </div>
        {canOperate && !taken && !asking && (
          <Button size="sm" disabled={busy} onClick={() => setAsking(true)}>
            <Check className="mr-1.5 h-4 w-4" aria-hidden="true" />
            Acknowledge
          </Button>
        )}
      </div>
      {asking && (
        <form className="mt-3 flex flex-wrap items-end gap-2 border-t pt-3"
              onSubmit={(e) => { e.preventDefault(); onAcknowledge(comment); setAsking(false); setComment('') }}>
          <div className="min-w-0 flex-1 basis-56 space-y-1.5">
            <Label htmlFor={`ack-${alarm.id}`} className="text-xs">Comment (optional)</Label>
            <Input id={`ack-${alarm.id}`} value={comment} maxLength={500} autoFocus
                   placeholder="What is being done about it"
                   onChange={(e) => setComment(e.target.value)} />
          </div>
          <Button type="submit" size="sm" disabled={busy}>Acknowledge</Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setAsking(false)}>Cancel</Button>
        </form>
      )}
    </div>
  )
}

function MuteCard({ data, now, canOperate, busy, act }: {
  data: AlarmList
  now: number
  canOperate: boolean
  busy: boolean
  act: (key: string, work: () => Promise<unknown>, done?: string) => Promise<void>
}) {
  const [reason, setReason] = useState('')
  if (data.mute) {
    return (
      <div role="status"
           className="flex flex-wrap items-center gap-3 rounded-lg border border-warning bg-warning/10 p-3 sm:p-4">
        <BellOff className="h-5 w-5 shrink-0 text-warning" aria-hidden="true" />
        <p className="min-w-0 flex-1 basis-56 text-sm">
          <span className="font-semibold">{muteWords(data.mute, now)}.</span>{' '}
          <span className="text-muted-foreground">
            Alarms are still raised and listed here; no message is sent for them.
          </span>
        </p>
        {canOperate && (
          <Button size="sm" variant="outline" disabled={busy}
                  onClick={() => act('unmute', unmuteAlarms, 'Messages are sent again')}>
            <BellRing className="mr-1.5 h-4 w-4" aria-hidden="true" />
            Send messages again
          </Button>
        )}
      </div>
    )
  }
  if (!canOperate) return null
  return (
    <Card>
      <CardContent className="flex flex-wrap items-end gap-3 p-3 sm:p-4">
        <div className="min-w-0 flex-1 basis-64 space-y-1.5">
          <Label htmlFor="mute-reason" className="text-sm font-medium">Mute the messages</Label>
          <p className="text-xs text-muted-foreground">
            For work that would set the alarms off. Alarms are still raised and listed; only the
            messages wait. Your name is shown with the mute.
          </p>
          <Input id="mute-reason" value={reason} maxLength={200} placeholder="Why (optional), e.g. changing the target"
                 onChange={(e) => setReason(e.target.value)} />
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={busy}
                  onClick={() => act('mute-hour', () => muteAlarms({ minutes: 60, reason }), 'Messages muted for 1 hour')
                    .then(() => setReason(''))}>
            <BellOff className="mr-1.5 h-4 w-4" aria-hidden="true" />
            For 1 hour
          </Button>
          <Button size="sm" variant="outline" disabled={busy}
                  onClick={() => act('mute-run', () => muteAlarms({ until_run_end: true, reason }),
                    'Messages muted until the run ends').then(() => setReason(''))}>
            <BellOff className="mr-1.5 h-4 w-4" aria-hidden="true" />
            Until the run ends
          </Button>
        </div>
      </CardContent>
    </Card>
  )
}

/** Notifications and a sound in this browser, for critical alarms. */
function ThisBrowserCard() {
  const { toast } = useToast()
  const [notify, setNotify] = useState(false)
  const [sound, setSound] = useState(false)
  const [support, setSupport] = useState<ReturnType<typeof notifySupport>>('default')

  // Read after mounting: the choice is in this browser's storage.
  useEffect(() => {
    const now = notifySupport()
    setSupport(now)
    setNotify(notifyWanted() && now === 'granted')
    setSound(soundWanted())
  }, [])

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">In this browser</CardTitle>
        <CardDescription>
          For critical alarms, while a WebDAQ page is open on this computer. The choice is kept in
          this browser only.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex items-start gap-3">
          <Switch id="alarm-notify" checked={notify} disabled={support === 'unsupported'}
                  onCheckedChange={async (on) => {
                    // The browser asks for its permission here, and only here.
                    const answer = await setNotifyWanted(on)
                    setSupport(answer)
                    setNotify(on && answer === 'granted')
                    if (on && answer === 'denied') {
                      toast({ title: 'The browser does not allow notifications from this page',
                              description: 'Allow them for this address in the browser\'s site settings, then switch this on again.' })
                    }
                  }} />
          <div className="min-w-0">
            <Label htmlFor="alarm-notify">Show a notification</Label>
            <p className="text-xs text-muted-foreground">
              {support === 'unsupported' ? 'This browser has no notifications.'
                : support === 'denied' ? 'The browser has blocked notifications for this page.'
                  : 'The browser will ask for your permission when you switch this on.'}
            </p>
          </div>
        </div>
        <div className="flex items-start gap-3">
          <Switch id="alarm-sound" checked={sound}
                  onCheckedChange={(on) => {
                    setSoundWanted(on)
                    setSound(on)
                    if (on) playAlarmSound()
                  }} />
          <div className="min-w-0">
            <Label htmlFor="alarm-sound" className="flex items-center gap-1.5">
              <Volume2 className="h-4 w-4" aria-hidden="true" />
              Play a sound
            </Label>
            <p className="text-xs text-muted-foreground">Three short tones; you hear them once when you switch this on.</p>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}
