'use client'

import { useState } from 'react'
import { Cog } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status-badge'
import type { SlowDevice } from '@/lib/api'
import { agoText, commandsBlocked, deviceStatus, lastActionText, modelText, readingIsBad, readingText, shownActions, shownReadings } from '@/lib/slow-control'
import { cn } from '@/lib/utils'
import { ActionButton } from './action-button'
import { DeviceSettings } from './device-settings'
import { Sparkline } from './sparkline'

/** One device: its state, readings with the last hour, its commands and settings. */
export function DeviceCard({ device, canAct, canConfigure, onChanged }: {
  device: SlowDevice
  canAct: boolean
  canConfigure: boolean
  onChanged: () => void
}) {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const status = deviceStatus(device.state)
  const ago = agoText(device.last_ok)
  const model = modelText(device)
  const last = lastActionText(device.last_action)
  const readings = shownReadings(device)
  const blocked = commandsBlocked(device)
  // Switched off here: the last values are old, and look it.
  const off = device.state === 'off'

  return (
    <Card className="min-w-0">
      <CardContent className="grid gap-3 p-4">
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

        {readings.length > 0 && (
          <dl className={cn('grid gap-1.5', off && 'opacity-50')}>
            {readings.map((r) => (
              <div key={r.id} className="grid grid-cols-[minmax(0,1fr)_auto_5rem] items-center gap-2 text-sm">
                <dt className="truncate text-muted-foreground" title={r.label}>{r.label}</dt>
                <dd className={cn('text-right font-mono tabular-nums', readingIsBad(r) && 'text-destructive',
                                  r.status !== 'ok' && !readingIsBad(r) && 'text-muted-foreground')}>
                  {readingText(r)}
                </dd>
                <dd>
                  {typeof r.value === 'number' || r.value === null
                    ? <Sparkline device={device.id} reading={r.id} log={r.kind === 'pressure'} className="h-5 w-20 text-primary/70" />
                    : <span />}
                </dd>
              </div>
            ))}
          </dl>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {canAct && shownActions(device).map((a) => (
            <ActionButton key={a.id} device={device} action={a} onDone={onChanged} blocked={blocked} />
          ))}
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
        <DeviceSettings device={device} open={settingsOpen} onOpenChange={setSettingsOpen} onChanged={onChanged} />
      )}
    </Card>
  )
}
