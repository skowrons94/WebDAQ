'use client'

import { useState } from 'react'
import { Cog } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status-badge'
import { ConfirmAction } from '@/components/ui/confirm-action'
import {
  connectSlowDevice, getSlowConfig, releaseSlowDevice, takeOverSlowDevice, updateSlowDevice,
  type ChassisConfig, type SlowDevice,
} from '@/lib/api'
import { useToast } from '@/components/ui/use-toast'
import { serverMessage } from '@/lib/logbook'
import { agoText, commandsBlocked, deviceStatus, lastActionText, modelText, readingIsBad, readingText, shownActions, shownReadings } from '@/lib/slow-control'
import { cn } from '@/lib/utils'
import { ActionButton } from './action-button'
import { ChassisEditor } from './chassis-editor'
import { DeviceSettings } from './device-settings'
import { Sparkline } from './sparkline'

// NI resets a network chassis when a computer reserves it.
const RESERVE_RESETS = 'Reserving the chassis resets it: every relay switches off (valves on their spring, TetrAMM and water as wired) until switched again.'

/** One device: its state, readings with the last hour, its commands and settings. */
export function DeviceCard({ device, canAct, canConfigure, onChanged }: {
  device: SlowDevice
  canAct: boolean
  canConfigure: boolean
  onChanged: () => void
}) {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [channelsOpen, setChannelsOpen] = useState(false)
  const [connecting, setConnecting] = useState(false)
  const { toast } = useToast()
  // Held by another computer: one more try when asked, never on its own.
  const connect = async () => {
    setConnecting(true)
    try {
      const d = await connectSlowDevice(device.id)
      if (d.state === 'busy') toast({ title: `${device.label}: still in use elsewhere`, description: d.error || undefined })
      onChanged()
    } catch (error) {
      toast({ title: 'Not connected', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    } finally {
      setConnecting(false)
    }
  }
  const takeOver = async () => {
    try {
      const d = await takeOverSlowDevice(device.id, device.label)
      if (d.state === 'busy') toast({ title: `${device.label}: still in use elsewhere`, description: d.error || undefined })
      onChanged()
    } catch (error) {
      toast({ title: 'Not taken over', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }
  // Read only on or off, from the card: the stored setup with only that changed.
  const readOnly = !!device.read_only
  const setReadOnly = async (on: boolean) => {
    try {
      const { requires: _r, protect: _p, ...channels } = await getSlowConfig(device.id)
      void _r; void _p
      await updateSlowDevice(device.id, { config: { ...channels, read_only: on } as ChassisConfig })
      toast({ title: on ? `${device.label}: read only` : `${device.label}: commands allowed` })
      onChanged()
    } catch (error) {
      toast({ title: 'Not changed', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }
  const release = async () => {
    try {
      await releaseSlowDevice(device.id, device.label)
      onChanged()
    } catch (error) {
      toast({ title: 'Not released', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }
  const chassis = device.port.startsWith('daqmx:') || device.port.startsWith('sim:ni_cdaq:')
  const status = deviceStatus(device.state)
  const ago = agoText(device.last_ok)
  const model = modelText(device)
  const last = lastActionText(device.last_action)
  const readings = shownReadings(device)
  const blocked = commandsBlocked(device)
  const actions = canAct ? shownActions(device) : []
  // A relay's or a valve's buttons sit on its own row.
  const rowActions = (id: string) => actions.filter((a) => a.reading === id)
  const shownIds = new Set(readings.map((r) => r.id))
  const otherActions = actions.filter((a) => !a.reading || !shownIds.has(a.reading))
  const off = device.state === 'off'
  // Not read now (off, in use elsewhere, not answering, released): the last values are old, and look it.
  const old = device.state !== 'ok'

  return (
    <Card className="min-w-0">
      <CardContent className="grid grid-cols-[minmax(0,1fr)] gap-3 p-4">
        <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
          <div className="min-w-0 flex-1">
            <h3 className="break-words font-semibold [overflow-wrap:anywhere]">{device.label}</h3>
            <p className="truncate text-xs text-muted-foreground" title={`${model} · ${device.port}`}>
              {model} · {device.port}
            </p>
          </div>
          <StatusBadge state={status.state} label={status.label} title={device.error || undefined} />
          {canConfigure && (
            <Button size="icon" variant="ghost" className="-my-1 h-8 w-8" aria-label={`Settings of ${device.label}`}
                    onClick={() => setSettingsOpen(true)}>
              <Cog className="h-4 w-4" />
            </Button>
          )}
        </div>

        {device.error && device.state !== 'ok' && !off && (
          <p className="text-xs text-destructive">{device.error}</p>
        )}
        {(device.state === 'busy' || device.state === 'released') && canAct && (
          <div className="flex flex-wrap gap-2">
            {chassis ? (
              <ConfirmAction
                trigger={<Button size="sm" variant="outline" className="h-8" disabled={connecting}>{connecting ? 'Connecting…' : 'Connect'}</Button>}
                title={`Connect ${device.label}?`}
                description={RESERVE_RESETS}
                confirmLabel="Connect"
                onConfirm={connect}
              />
            ) : (
              <Button size="sm" variant="outline" className="h-8" disabled={connecting} onClick={() => void connect()}>
                {connecting ? 'Connecting…' : 'Connect'}
              </Button>
            )}
            {chassis && canConfigure && (
              <ConfirmAction
                trigger={<Button size="sm" variant="outline" className="h-8 text-destructive">Take over</Button>}
                title={`Take ${device.label} over?`}
                description={`The other computer (LabVIEW) loses the chassis. ${RESERVE_RESETS}`}
                confirmLabel="Take over"
                onConfirm={takeOver}
              />
            )}
          </div>
        )}

        {readings.length > 0 && (
          <dl className={cn('grid gap-1.5', old && 'opacity-50')}>
            {readings.map((r) => {
              const own = rowActions(r.id)
              return (
                <div key={r.id} className={cn('grid items-center gap-2 text-sm',
                                              own.length ? 'grid-cols-[minmax(0,1fr)_auto_auto]' : 'grid-cols-[minmax(0,1fr)_auto_5rem]')}>
                  <dt className="truncate text-muted-foreground" title={r.label}>{r.label}</dt>
                  <dd className={cn('text-right font-mono tabular-nums', readingIsBad(r) && 'text-destructive',
                                    r.status !== 'ok' && !readingIsBad(r) && 'text-muted-foreground')}
                      title={r.text || undefined}>
                    {readingText(r)}
                  </dd>
                  <dd className={cn(own.length && 'flex gap-1')}>
                    {own.length
                      ? own.map((a) => <ActionButton key={a.id} device={device} action={a} onDone={onChanged} blocked={blocked} compact />)
                      : typeof r.value === 'number' || r.value === null
                        ? <Sparkline device={device.id} reading={r.id} log={r.kind === 'pressure'} className="h-5 w-20 text-primary/70" />
                        : <span />}
                  </dd>
                </div>
              )
            })}
          </dl>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {otherActions.map((a) => (
            <ActionButton key={a.id} device={device} action={a} onDone={onChanged} blocked={blocked} />
          ))}
          {chassis && canConfigure && (
            <ConfirmAction
              trigger={<Button size="sm" variant="outline" className="h-8">{readOnly ? 'Allow commands' : 'Read only'}</Button>}
              title={readOnly ? `Allow commands on ${device.label}?` : `Make ${device.label} read only?`}
              description={readOnly
                ? (device.trips_now?.length
                  ? `Its trips act at once: ${device.trips_now.join('; ')}. Then its valves and relays can be switched from WebDAQ, each with its confirmation and interlocks.`
                  : 'Its valves and relays can then be switched from WebDAQ, each with its confirmation and interlocks, and its trips release relays by themselves. Nothing is switched now.')
                : 'No command is sent any more; its trips only announce. Nothing is switched now.'}
              confirmLabel={readOnly ? 'Allow commands' : 'Read only'}
              onConfirm={() => setReadOnly(!readOnly)}
            />
          )}
          {chassis && canConfigure && !off && device.state !== 'busy' && device.state !== 'released' && (
            <ConfirmAction
              trigger={<Button size="sm" variant="outline" className="h-8">Release</Button>}
              title={`Release ${device.label}?`}
              description="WebDAQ stops reading it and gives up the chassis, so another computer (LabVIEW) can reserve it. No output changes."
              confirmLabel="Release"
              onConfirm={release}
            />
          )}
          <span className="ml-auto text-xs text-muted-foreground">{ago && `Read ${ago}`}</span>
        </div>
        {last && (
          <p className={cn('-mt-1 truncate text-xs', device.last_action?.ok ? 'text-muted-foreground' : 'text-destructive')}
             title={device.last_action?.message || last}>
            {last}
          </p>
        )}
      </CardContent>
      {canConfigure && (
        <DeviceSettings device={device} open={settingsOpen} onOpenChange={setSettingsOpen} onChanged={onChanged}
                        onChannels={() => setChannelsOpen(true)} />
      )}
      {canConfigure && device.driver === 'ni_cdaq' && (
        <ChassisEditor device={device} open={channelsOpen} onOpenChange={setChannelsOpen} onChanged={onChanged} />
      )}
    </Card>
  )
}
