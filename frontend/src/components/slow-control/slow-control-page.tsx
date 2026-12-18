'use client'

import { useCallback, useEffect, useState } from 'react'
import { Gauge, Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/ui/empty-state'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { getSlowScheme, type SlowScheme } from '@/lib/api'
import { PageHeader } from '@/components/page-header'
import { useAccount } from '@/hooks/use-account'
import { AddDevice } from './add-device'
import { DeviceCard } from './device-card'
import { SchemeView } from './scheme-view'
import { SetupMenu } from './setup-menu'
import { useSlowDevices } from './use-slow-devices'

/** Gauges and pumps: their readings, their commands, and adding them. */
export function SlowControlPage() {
  const { role } = useAccount()
  const admin = role === 'admin'
  const canAct = role === 'admin' || role === 'operator'
  const { devices, failed, reload } = useSlowDevices(2000)
  const [adding, setAdding] = useState(false)
  // A drawing of the setup, when the experiment has one: shown first.
  const [scheme, setScheme] = useState<SlowScheme | null>(null)
  const [view, setView] = useState<'scheme' | 'devices'>('scheme')
  const loadScheme = useCallback(() => {
    getSlowScheme().then(setScheme).catch(() => setScheme(null))
  }, [])
  useEffect(loadScheme, [loadScheme])
  const showScheme = !!scheme && view === 'scheme'

  return (
    <>
      <PageHeader
        title="Slow control"
        actions={admin ? (
          <div className="flex gap-2">
            <SetupMenu onLoaded={() => { void reload(); loadScheme() }} />
            {devices?.length ? (
              <Button size="sm" onClick={() => setAdding(true)}>
                <Plus className="mr-1.5 h-4 w-4" />Add device
              </Button>
            ) : null}
          </div>
        ) : undefined}
      />
      {failed && <p className="mb-3 text-sm text-destructive" role="alert">{failed}</p>}
      {scheme && (
        <ToggleGroup type="single" value={view} size="sm" className="mb-3 justify-start" aria-label="View"
                     onValueChange={(v) => v && setView(v as 'scheme' | 'devices')}>
          <ToggleGroupItem value="scheme" className="px-3 text-xs">Scheme</ToggleGroupItem>
          <ToggleGroupItem value="devices" className="px-3 text-xs">Devices</ToggleGroupItem>
        </ToggleGroup>
      )}
      {showScheme && devices && (
        <SchemeView scheme={scheme} devices={devices} canAct={canAct} onChanged={() => void reload()} />
      )}
      {devices === null && !failed ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : showScheme ? null : devices && devices.length === 0 ? (
        <EmptyState icon={Gauge} title="No devices yet"
          action={admin ? <Button onClick={() => setAdding(true)}><Plus className="mr-1.5 h-4 w-4" />Find devices</Button> : undefined} />
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 2xl:grid-cols-3">
          {(devices ?? []).map((d) => (
            <DeviceCard key={d.id} device={d} canAct={canAct} canConfigure={admin} onChanged={() => void reload()} />
          ))}
        </div>
      )}
      {admin && <AddDevice open={adding} onOpenChange={setAdding} onAdded={() => void reload()} />}
    </>
  )
}
