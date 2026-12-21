'use client'

import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, Check, HelpCircle, Pencil, Plus, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { StatusBadge, type StatusState } from '@/components/ui/status-badge'
import { useToast } from '@/components/ui/use-toast'
import { ackSlowTrip, getSlowInterlocks, type SlowDevice, type SlowInterlocks, type SlowTrip } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'
import { InterlockEditor } from './interlock-editor'
import { TripEditor } from './trip-editor'

/** A trip as one badge: tripped, danger now (already closed), a reading lost, or armed. */
function tripBadge(t: SlowTrip): { state: StatusState; label: string } {
  if (t.tripped) return { state: 'error', label: 'Tripped' }
  if (t.danger_now) return t.released ? { state: 'warning', label: 'Danger, released' } : { state: 'warning', label: 'Would trip' }
  if (t.conditions.some((c) => c.holds === null)) return { state: 'unknown', label: 'Reading lost' }
  return { state: 'ready', label: 'Armed' }
}

type Action = SlowInterlocks['actions'][number]

/** A device with commands (a read only chassis too: its rules are listed). */
export const hasCommands = (d: SlowDevice) => d.driver === 'ni_cdaq' || d.actions.length > 0

/**
 * Every command of each chassis with what must hold before it is sent, and
 * whether each condition holds now: why a command would be refused.
 * Administrators change the conditions here.
 */
export function InterlocksView({ devices, canEdit, canAct }: { devices: SlowDevice[]; canEdit: boolean; canAct: boolean }) {
  const commanded = devices.filter(hasCommands)
  if (!commanded.length) return <p className="text-sm text-muted-foreground">No device has commands.</p>
  return (
    <div className="grid gap-4">
      {commanded.map((d) => <DeviceInterlocks key={d.id} device={d} devices={devices} canEdit={canEdit} canAct={canAct} />)}
    </div>
  )
}

function DeviceInterlocks({ device, devices, canEdit, canAct }: {
  device: SlowDevice; devices: SlowDevice[]; canEdit: boolean; canAct: boolean
}) {
  const { toast } = useToast()
  const [data, setData] = useState<SlowInterlocks | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [editing, setEditing] = useState<Action | null>(null)
  // A trip being edited: its index, or 'new'.
  const [trip, setTrip] = useState<number | 'new' | null>(null)
  const acknowledge = async (index: number, action: string) => {
    try {
      setData(await ackSlowTrip(device.id, index, action))
      toast({ title: 'Trip acknowledged' })
    } catch (error) {
      toast({ title: 'Not acknowledged', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }
  const load = useCallback(() => {
    getSlowInterlocks(device.id).then((d) => { setData(d); setFailed(null) })
      .catch(() => setFailed('The interlocks could not be read.'))
  }, [device.id])
  useEffect(() => {
    load()
    const t = window.setInterval(load, 2000)
    return () => window.clearInterval(t)
  }, [load])

  const releases = new Set((data?.safe_actions ?? []).map((a) => a.id))
  // One card per valve or relay, its commands as rows.
  const groups = new Map<string, Action[]>()
  for (const a of data?.actions ?? []) groups.set(a.target, [...(groups.get(a.target) ?? []), a])

  return (
    <section className="grid gap-2">
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h2 className="font-semibold">{device.label}</h2>
        {data?.read_only && <span className="text-xs text-muted-foreground">Read only: no command is sent, a trip only announces.</span>}
      </div>
      {failed && <p className="text-sm text-destructive">{failed}</p>}
      {data && (data.trips.length > 0 || (canEdit && data.safe_actions.length > 0)) && (
        <Card className="min-w-0">
          <CardContent className="grid gap-3 p-4">
            <div className="flex items-center gap-2">
              <h3 className="font-medium">Trips</h3>
              <span className="text-xs text-muted-foreground">released by WebDAQ by itself</span>
              {canEdit && (
                // The reason on a wrapper: a disabled button gets no hover.
                <span className="ml-auto inline-flex"
                      title={data.safe_actions.some((a) => !data.protect.some((r) => r.action === a.id)) ? undefined : 'Every output has its trip'}>
                  <Button size="sm" variant="outline" className="h-8" onClick={() => setTrip('new')}
                          disabled={!data.safe_actions.some((a) => !data.protect.some((r) => r.action === a.id))}>
                    <Plus className="mr-1.5 h-3.5 w-3.5" />Trip
                  </Button>
                </span>
              )}
            </div>
            {data.trips.length === 0 && <p className="text-sm text-muted-foreground">None: nothing is released by itself.</p>}
            {data.trips.map((t) => (
              <div key={t.index} className="grid gap-1.5 border-t pt-3 first-of-type:border-t-0 first-of-type:pt-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium">{t.target}</span>
                  <StatusBadge className="ml-auto" {...tripBadge(t)} />
                  {canAct && t.tripped && (
                    <ConfirmAction
                      trigger={<Button size="sm" variant="outline" className="h-7" disabled={!!t.danger_now}
                                       title={t.danger_now ? `Still: ${t.danger_now}` : undefined}>Acknowledge</Button>}
                      title={`Acknowledge the trip of ${t.target}?`}
                      description="A person may switch it again; nothing is switched now."
                      confirmLabel="Acknowledge" onConfirm={() => acknowledge(t.index, t.action)} />
                  )}
                  {canEdit && (
                    <Button size="icon" variant="ghost" className="h-7 w-7" aria-label={`Edit trip ${t.index + 1}, of ${t.target}`}
                            onClick={() => setTrip(t.index)}>
                      <Pencil className="h-3.5 w-3.5" />
                    </Button>
                  )}
                </div>
                {t.tripped && t.why && <p className="text-sm text-destructive">Tripped{t.at ? ` ${new Date(t.at * 1000).toLocaleString()}` : ''}: {t.why}</p>}
                {t.failed && !t.confirmed && <p className="text-sm text-destructive">Did not reach its released state: check it.</p>}
                <ul className="grid gap-1 text-sm">
                  {t.conditions.map((c, i) => (
                    <li key={i} className="flex gap-2">
                      {c.holds === true ? <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" aria-label="danger now" />
                        : c.holds === null ? <HelpCircle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-label="not known now" />
                        : <Check className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-label="fine" />}
                      <span className="min-w-0">{c.text}<span className="ml-2 text-xs text-muted-foreground">now: {c.now}</span></span>
                    </li>
                  ))}
                </ul>
                <p className="text-xs text-muted-foreground">
                  {t.lost_s ? `A reading lost for ${t.lost_s} s fires it too.` : 'A lost reading is announced; nothing is released.'}
                </p>
              </div>
            ))}
          </CardContent>
        </Card>
      )}
      <div className="grid grid-cols-[minmax(0,1fr)] gap-3 md:grid-cols-2 2xl:grid-cols-3">
        {Array.from(groups.entries()).map(([target, actions]) => (
          <Card key={target} className="min-w-0">
            <CardContent className="grid gap-3 p-4">
              <h3 className="font-medium">{target}</h3>
              {actions.map((a) => (
                <div key={a.id} className="grid gap-1.5">
                  <div className="flex items-center gap-2">
                    <span className="text-sm">{a.label}</span>
                    <StatusBadge className="ml-auto" state={!a.conditions.length ? 'off' : a.allowed ? 'ready' : 'warning'}
                                 label={releases.has(a.id) && !a.conditions.length ? 'Always allowed'
                                   : !a.conditions.length ? 'No conditions' : a.allowed ? 'Allowed now' : 'Refused now'} />
                    {/* A release (closing a valve that closes without power) takes no interlock. */}
                    {canEdit && !releases.has(a.id) && (
                      <Button size="icon" variant="ghost" className="h-7 w-7" aria-label={`Edit the conditions of ${target}: ${a.label}`}
                              onClick={() => setEditing(a)}>
                        <Pencil className="h-3.5 w-3.5" />
                      </Button>
                    )}
                  </div>
                  {a.conditions.length > 0 && (
                    <ul className="grid gap-1 text-sm">
                      {a.conditions.map((c, i) => (
                        <li key={i} className="flex gap-2">
                          {c.ok ? <Check className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-label="holds" />
                                : <X className="mt-0.5 h-4 w-4 shrink-0 text-destructive" aria-label="does not hold" />}
                          <span className="min-w-0">
                            {c.text}
                            {!c.ok && c.now && <span className="block text-xs text-muted-foreground">now: {c.now}</span>}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </CardContent>
          </Card>
        ))}
      </div>
      {canEdit && data && trip !== null && (
        <TripEditor device={device} devices={devices} data={data} index={trip === 'new' ? null : trip}
                    onClose={() => setTrip(null)} onSaved={(d) => { setData(d); setTrip(null) }} />
      )}
      {canEdit && data && editing && (
        <InterlockEditor device={device} devices={devices} action={editing} requires={data.requires}
                         onClose={() => setEditing(null)} onSaved={(d) => { setData(d); setEditing(null) }} />
      )}
    </section>
  )
}
