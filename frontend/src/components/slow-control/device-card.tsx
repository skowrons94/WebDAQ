'use client'

import { useState } from 'react'
import { Cog } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status-badge'
import type { SlowDevice } from '@/lib/api'
import { agoText, deviceStatus, readingIsBad, readingText } from '@/lib/slow-control'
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

  return (
    <Card className="min-w-0">
      <CardContent className="grid gap-3 p-4">
        <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
          <div className="min-w-0 flex-1">
            <h3 className="truncate font-semibold" title={device.label}>{device.label}</h3>
            <p className="truncate text-xs text-muted-foreground" title={`${device.model || device.driver_label || device.driver} · ${device.port}`}>
              {device.model || device.driver_label || device.driver} · {device.port}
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

        {device.error && device.state !== 'ok' && (
          <p className="text-xs text-destructive">{device.error}</p>
        )}

        {device.readings.length > 0 && (
          <dl className="grid gap-1.5">
            {device.readings.map((r) => (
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
          {canAct && device.actions.map((a) => (
            <ActionButton key={a.id} device={device} action={a} onDone={onChanged} />
          ))}
          <span className="ml-auto text-xs text-muted-foreground">{ago && `Read ${ago}`}</span>
        </div>
      </CardContent>
      {canConfigure && (
        <DeviceSettings device={device} open={settingsOpen} onOpenChange={setSettingsOpen} onChanged={onChanged} />
      )}
    </Card>
  )
}
