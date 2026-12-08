'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import {
  BellOff, BellRing, Check, Loader2, Mail, MessageSquare, Send, Volume2, Webhook,
} from 'lucide-react'

import { SeverityBadge } from '@/components/alarms/severity-badge'
import { HideMenu } from '@/components/hide-menu'
import { useHidden, useSnoozeStore } from '@/store/snooze-store'
import { formatTime } from '@/lib/datetime'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { useRunStatus } from '@/hooks/use-run-status'
import { refreshAlarms } from '@/hooks/use-alarms'
import {
  alarmDuration, alarmStory, currentValueText, muteWords, transportState, transportWords,
  type Alarm, alarmHideKey,
} from '@/lib/alarm-rules'
import {
  acknowledgeAlarm, getAlarms, muteAlarms, serverMessage, unmuteAlarms, type AlarmList,
} from '@/lib/api'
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
  // Why the list could not be read: no answer at all, or an error the server gave.
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [now, setNow] = useState(() => Date.now() / 1000)

  const load = useCallback(async () => {
    try {
      setData(await getAlarms(100))
      setFailed(null)
    } catch (error) {
      // Keep what was listed: an empty list would say "nothing is wrong".
      const status = (error as { response?: { status?: number } })?.response?.status
      setFailed(status
        ? serverMessage(error, `The DAQ server could not list the alarms (error ${status}). See Troubleshoot.`)
        : 'DAQ server not reachable.')
    }
    setNow(Date.now() / 1000)
  }, [])

  useEffect(() => {
    void load()
    const timer = setInterval(() => { void load() }, POLL_MS)
    return () => clearInterval(timer)
  }, [load])

  /** Whether it was done: a refusal keeps what was typed (comment, reason). */
  async function act(key: string, work: () => Promise<unknown>, done?: string): Promise<boolean> {
    try {
      setBusy(key)
      await work()
      await load()
      void refreshAlarms()
      if (done) toast({ title: done })
      return true
    } catch (error) {
      toast({ title: serverMessage(error, 'Refused by the DAQ server'),
              variant: 'destructive' })
      return false
    } finally {
      setBusy(null)
    }
  }

  if (!data) {
    return (
      <Card className="mb-4">
        <CardContent className="flex items-center justify-center py-12 text-sm text-muted-foreground">
          {failed ? failed
            : <Loader2 className="h-5 w-5 animate-spin" aria-label="Loading" />}
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="mb-6 space-y-4">
      {failed && (
        <p role="alert" className="rounded-md border border-warning/60 bg-warning/10 px-3 py-2 text-sm">
          {failed} This may be out of date.
        </p>
      )}
      {!data.watching && (
        <Link href="/settings?view=notifications#alerts"
              className="block rounded-md border border-warning/60 bg-warning/10 px-3 py-2 text-sm hover:bg-warning/15">
          <span className="font-medium">Alarm watcher off.</span> No alarm can be raised. Start it in
          Settings, Notifications.
        </Link>
      )}

      <MuteCard data={data} now={now} canOperate={canOperate} busy={busy !== null} act={act} />

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-lg">
            <BellRing className="h-4 w-4" aria-hidden="true" />
            Active alarms
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          {data.active.length === 0 ? (
            <p className="rounded-md border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
              No active alarms.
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
          <CardTitle className="text-lg">Delivery health</CardTitle>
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
                        && ` ${data.health[name].suppressed} held back by the hourly limit.`}
                    </span>
                  </span>
                </li>
              )
            })}
          </ul>
        </CardContent>
      </Card>

      <ThisBrowserCard />

      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Past alarms</CardTitle>
          <CardDescription>
            Sent messages are in{' '}
            <Link href="/troubleshoot" className="underline underline-offset-2">Troubleshoot</Link>.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {data.history.length === 0 ? (
            <p className="rounded-md border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
              None yet.
            </p>
          ) : (
            <ul className="divide-y">
              {data.history.map((alarm) => (
                <li key={alarm.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 py-2.5">
                  <SeverityBadge severity={alarm.severity} quiet className="mt-0.5" />
                  <div className="min-w-0 flex-1 basis-56">
                    <p className="text-sm font-medium">
                      {alarm.title}{alarmSubject(alarm)}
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

/** " (board 0)" after the title; a run's problem is its message's first
 *  line instead (the history, which shows no message, gives it after a colon). */
function alarmSubject(alarm: Alarm, inMessage = false): string {
  if (!alarm.subject) return ''
  if (alarm.lines[0] === alarm.subject) return inMessage ? '' : `: ${alarm.subject}`
  return ` (board ${alarm.subject})`
}

function ActiveAlarm({ alarm, now, canOperate, busy, onAcknowledge }: {
  alarm: Alarm
  now: number
  canOperate: boolean
  busy: boolean
  onAcknowledge: (comment: string) => Promise<boolean>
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
          <p className="font-medium">{alarm.title}{alarmSubject(alarm, true)}</p>
          {alarm.lines.map((line, index) => (
            <p key={index} className="break-words text-sm text-muted-foreground">{line}</p>
          ))}
          {currentValueText(alarm) && <p className="text-sm font-medium">{currentValueText(alarm)}</p>}
          <p className="mt-1 text-xs text-muted-foreground">
            {capital(alarmStory(alarm, now))}; on for {alarmDuration(alarm, now)}.
            {alarm.notifications > 1 ? ` Sent ${alarm.notifications} times.` : ''}
          </p>
          {alarm.comment && <p className="text-xs text-muted-foreground">Comment: {alarm.comment}</p>}
          {alarm.action && <p className="text-xs font-medium">{alarm.action}</p>}
        </div>
        <HiddenOrHide alarm={alarm} />
        {canOperate && !taken && !asking && (
          <div className="flex flex-col items-start gap-1 sm:items-end">
            <Button size="sm" disabled={busy} onClick={() => setAsking(true)} aria-describedby={`ack-note-${alarm.id}`}>
              <Check className="mr-1.5 h-4 w-4" aria-hidden="true" />
              Acknowledge
            </Button>
            <span id={`ack-note-${alarm.id}`} className="text-xs text-muted-foreground">Stops reminders</span>
          </div>
        )}
      </div>
      {asking && (
        <form className="mt-3 flex flex-wrap items-end gap-2 border-t pt-3"
              onSubmit={(e) => {
                e.preventDefault()
                void onAcknowledge(comment).then((ok) => { if (ok) { setAsking(false); setComment('') } })
              }}>
          <div className="min-w-0 flex-1 basis-56 space-y-1.5">
            <Label htmlFor={`ack-${alarm.id}`} className="text-xs">Comment (optional)</Label>
            <Input id={`ack-${alarm.id}`} value={comment} maxLength={500} autoFocus
                   placeholder="What is being done"
                   onKeyDown={(e) => {
                     // Enter acknowledges, also where the browser would not submit on its own.
                     if (e.key === 'Enter' && !busy) { e.preventDefault(); e.currentTarget.form?.requestSubmit() }
                   }}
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
  act: (key: string, work: () => Promise<unknown>, done?: string) => Promise<boolean>
}) {
  const [reason, setReason] = useState('')
  const isRunning = useRunStatus((state) => state.isRunning)
  if (data.mute) {
    return (
      <div role="status"
           className="flex flex-wrap items-center gap-3 rounded-lg border border-warning bg-warning/10 p-3 sm:p-4">
        <BellOff className="h-5 w-5 shrink-0 text-warning" aria-hidden="true" />
        <p className="min-w-0 flex-1 basis-56 text-sm">
          <span className="font-semibold">{muteWords(data.mute, now)}.</span>{' '}
          <span className="text-muted-foreground">
            Alarms are still listed. No messages are sent.
          </span>
        </p>
        {canOperate && (
          <Button size="sm" variant="outline" disabled={busy}
                  onClick={() => act('unmute', unmuteAlarms, 'Messages resumed')}>
            <BellRing className="mr-1.5 h-4 w-4" aria-hidden="true" />
            Resume messages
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
          <Label htmlFor="mute-reason" className="text-sm font-medium">Mute messages</Label>
          <p className="text-xs text-muted-foreground">
            Alarms are still listed.
          </p>
          <Input id="mute-reason" value={reason} maxLength={200} placeholder="Reason"
                 onChange={(e) => setReason(e.target.value)} />
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={busy}
                  onClick={() => act('mute-hour', () => muteAlarms({ minutes: 60, reason }), 'Messages muted for 1 hour')
                    .then((ok) => { if (ok) setReason('') })}>
            <BellOff className="mr-1.5 h-4 w-4" aria-hidden="true" />
            For 1 hour
          </Button>
          <Button size="sm" variant="outline" disabled={busy || !isRunning}
                  title={isRunning ? undefined : 'No run is going'}
                  onClick={() => act('mute-run', () => muteAlarms({ until_run_end: true, reason }),
                    'Messages muted until the run ends').then((ok) => { if (ok) setReason('') })}>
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
        <CardTitle className="text-lg">Browser notifications</CardTitle>
        <CardDescription>Critical alarms, while a WebDAQ page is open.</CardDescription>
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
                      toast({ title: 'Notifications blocked by the browser',
                              description: 'Allow them in the site settings, then switch this on again.' })
                    }
                  }} />
          <div className="min-w-0">
            <Label htmlFor="alarm-notify">Show a notification</Label>
            <p className="text-xs text-muted-foreground">
              {support === 'unsupported' ? 'Not supported by this browser.'
                : support === 'denied' ? 'Blocked by the browser.'
                  : 'The browser asks for permission.'}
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
            <p className="text-xs text-muted-foreground">Three short tones.</p>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}

/** "Hide for me", or, once hidden, until when and the way back. */
function HiddenOrHide({ alarm }: { alarm: Alarm }) {
  const key = alarmHideKey(alarm)
  const isHidden = useHidden()
  const until = useSnoozeStore((st) => st.hidden[key])
  const show = useSnoozeStore((st) => st.show)
  if (!isHidden(key)) return <HideMenu keys={[key]} what="this alarm" />
  return (
    <span className="flex items-center gap-2 text-xs text-muted-foreground">
      Hidden for you until {formatTime(until * 1000, { browser: 'iso', seconds: false })}
      <button type="button" className="underline underline-offset-2 hover:text-foreground" onClick={() => void show(key)}>Show</button>
    </span>
  )
}
