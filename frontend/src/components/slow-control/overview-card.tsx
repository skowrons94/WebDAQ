'use client'

import Link from 'next/link'
import { Card, CardContent } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status-badge'
import { deviceStatus, mainReadings, readingIsBad, readingText } from '@/lib/slow-control'
import { cn } from '@/lib/utils'
import { useSlowDevices } from './use-slow-devices'

/** The gauges and pumps on the Overview: one line each. Nothing when there are none. */
export function SlowControlCard() {
  const { devices } = useSlowDevices(2000)
  if (!devices?.length) return null
  return (
    <Card>
      <CardContent className="grid gap-2 p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Slow control</h2>
          <Link href="/slow-control" className="text-xs text-muted-foreground underline-offset-2 hover:underline">Open</Link>
        </div>
        <ul className="grid gap-1.5">
          {devices.map((d) => {
            const status = deviceStatus(d.state)
            return (
              <li key={d.id} className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-0.5 text-sm">
                <span className="flex min-w-0 items-center gap-2 font-medium">
                  <span className="break-words [overflow-wrap:anywhere]">{d.label}</span>
                  <StatusBadge size="sm" state={status.state} label={status.label} />
                </span>
                {mainReadings(d).map((r) => (
                  <span key={r.id} className={cn('whitespace-nowrap text-muted-foreground', d.state === 'off' && 'opacity-50')}>
                    {r.label}{' '}
                    <span className={cn('font-mono tabular-nums text-foreground', readingIsBad(r) && 'text-destructive')}>{readingText(r)}</span>
                  </span>
                ))}
              </li>
            )
          })}
        </ul>
      </CardContent>
    </Card>
  )
}
