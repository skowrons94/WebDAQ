'use client'

import { useCallback, useEffect, useState } from 'react'
import { Gauge, Pencil, Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/ui/empty-state'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { getSlowLoadStatus, getSlowScheme, removeSlowUnloaded, type SlowLoadStatus, type SlowScheme } from '@/lib/api'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { PageHeader } from '@/components/page-header'
import { useAccount } from '@/hooks/use-account'
import { useToast } from '@/components/ui/use-toast'
import { serverMessage } from '@/lib/logbook'
import { AddDevice } from './add-device'
import { DeviceCard } from './device-card'
import { hasCommands, InterlocksView } from './interlocks-view'
import { SchemeEditor } from './scheme-editor'
import { SchemeView } from './scheme-view'
import { SetupMenu } from './setup-menu'
import { useSlowDevices } from './use-slow-devices'

type View = 'scheme' | 'devices' | 'interlocks'

/** Gauges and pumps: their readings, their commands, and adding them. */
export function SlowControlPage() {
  const { role } = useAccount()
  const admin = role === 'admin'
  const canAct = role === 'admin' || role === 'operator'
  const { devices, failed, reload } = useSlowDevices(2000)
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState(false)
  // A drawing of the setup, when the experiment has one: shown first.
  const [scheme, setScheme] = useState<SlowScheme | null>(null)
  const [view, setView] = useState<View>('scheme')
  const loadScheme = useCallback(() => {
    getSlowScheme().then(setScheme).catch(() => setScheme(null))
  }, [])
  useEffect(loadScheme, [loadScheme])
  // What the stored setup could not bring back as it was: said at the top, never silent.
  const { toast } = useToast()
  const [status, setStatus] = useState<SlowLoadStatus | null>(null)
  // Again every 10 s: a note on an old rule goes once the rule is fixed.
  useEffect(() => {
    const load = () => { getSlowLoadStatus().then(setStatus).catch(() => setStatus(null)) }
    load()
    const timer = setInterval(load, 10000)
    return () => clearInterval(timer)
  }, [])
  const hasChassis = !!devices?.some(hasCommands)
  // The scheme opens first when there is one; else the devices.
  const shown: View = view === 'scheme' && !scheme && !editing ? 'devices' : view === 'interlocks' && !hasChassis ? 'devices' : view
  const showScheme = shown === 'scheme'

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
      {status && (status.unloaded.length > 0 || status.notes.length > 0) && (
        <div className="mb-3 rounded-md border border-destructive/50 bg-destructive/5 p-3 text-sm" role="alert">
          {status.unloaded.map((d) => (
            <div key={d.label} className="flex flex-wrap items-center gap-2">
              <p className="font-medium text-destructive">
                {d.label} is not loaded ({d.why || status.load_error}):{' '}
                {d.driver === 'ni_cdaq' ? 'its interlocks and trips do not run.' : 'rules that read it see it as not here.'}
              </p>
              {admin && (
                <ConfirmAction
                  trigger={<Button size="sm" variant="destructiveOutline" className="h-7">Take out of the file</Button>}
                  title={`Take ${d.label} out of the file?`}
                  description="Its stored setup goes; then add it again, or load a setup that has it."
                  confirmLabel="Take out"
                  onConfirm={async () => {
                    try {
                      await removeSlowUnloaded(d.label)
                      setStatus(await getSlowLoadStatus())
                      toast({ title: `${d.label} taken out` })
                    } catch (error) {
                      toast({ title: 'Not taken out', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
                    }
                  }}
                />
              )}
            </div>
          ))}
          {status.notes.length > 0 && (
            <>
              <p className="font-medium">Read otherwise than the setup says:</p>
              <ul className="list-disc pl-5">{status.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
            </>
          )}
        </div>
      )}
      {(scheme || hasChassis || (admin && !!devices?.length)) && (
        <div className="mb-3 flex flex-wrap items-center gap-2">
          {/* The reason on a wrapper: disabled items get no hover. */}
          <span className="inline-flex" title={editing ? 'Save or cancel the scheme first' : undefined}>
            <ToggleGroup type="single" value={shown} size="sm" className="justify-start" aria-label="View"
                         disabled={editing}
                         onValueChange={(v) => { if (v) { setView(v as View); setEditing(false) } }}>
              {(scheme || editing) && <ToggleGroupItem value="scheme" className="px-3 text-xs">Scheme</ToggleGroupItem>}
              <ToggleGroupItem value="devices" className="px-3 text-xs">Devices</ToggleGroupItem>
              {hasChassis && <ToggleGroupItem value="interlocks" className="px-3 text-xs">Interlocks</ToggleGroupItem>}
            </ToggleGroup>
          </span>
          {admin && !editing && (shown === 'scheme' || !scheme) && devices && devices.length > 0 && (
            <Button size="sm" variant="outline" className="ml-auto h-8" onClick={() => { setEditing(true); setView('scheme') }}>
              <Pencil className="mr-1.5 h-3.5 w-3.5" />{scheme ? 'Edit scheme' : 'Draw scheme'}
            </Button>
          )}
        </div>
      )}
      {showScheme && devices && editing && (
        <SchemeEditor scheme={scheme} devices={devices} onCancel={() => setEditing(false)}
                      onSaved={(s) => { setScheme(s); setEditing(false); if (!s) setView('devices') }} />
      )}
      {showScheme && devices && !editing && scheme && (
        <SchemeView scheme={scheme} devices={devices} canAct={canAct} onChanged={() => void reload()} />
      )}
      {shown === 'interlocks' && devices && <InterlocksView devices={devices} canEdit={admin} canAct={canAct} />}
      {devices === null && !failed ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : shown !== 'devices' ? null : devices && devices.length === 0 ? (
        <EmptyState icon={Gauge} title="No devices yet"
          action={admin ? <Button onClick={() => setAdding(true)}><Plus className="mr-1.5 h-4 w-4" />Find devices</Button> : undefined} />
      ) : (
        <div className="grid grid-cols-[minmax(0,1fr)] gap-3 md:grid-cols-2 2xl:grid-cols-3">
          {(devices ?? []).map((d) => (
            <DeviceCard key={d.id} device={d} canAct={canAct} canConfigure={admin} onChanged={() => void reload()} />
          ))}
        </div>
      )}
      {admin && <AddDevice open={adding} onOpenChange={setAdding} onAdded={() => void reload()} />}
    </>
  )
}
