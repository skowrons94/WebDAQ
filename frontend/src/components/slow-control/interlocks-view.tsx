'use client'

import { useCallback, useEffect, useState } from 'react'
import { Check, Pencil, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status-badge'
import { getSlowInterlocks, type SlowDevice, type SlowInterlocks } from '@/lib/api'
import { InterlockEditor } from './interlock-editor'

type Action = SlowInterlocks['actions'][number]

/** A device with commands (a read only chassis too: its rules are listed). */
export const hasCommands = (d: SlowDevice) => d.driver === 'ni_cdaq' || d.actions.length > 0

/**
 * Every command of each chassis with what must hold before it is sent, and
 * whether each condition holds now: why a command would be refused.
 * Administrators change the conditions here.
 */
export function InterlocksView({ devices, canEdit }: { devices: SlowDevice[]; canEdit: boolean }) {
  const commanded = devices.filter(hasCommands)
  if (!commanded.length) return <p className="text-sm text-muted-foreground">No device has commands.</p>
  return (
    <div className="grid gap-4">
      {commanded.map((d) => <DeviceInterlocks key={d.id} device={d} devices={devices} canEdit={canEdit} />)}
    </div>
  )
}

function DeviceInterlocks({ device, devices, canEdit }: { device: SlowDevice; devices: SlowDevice[]; canEdit: boolean }) {
  const [data, setData] = useState<SlowInterlocks | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [editing, setEditing] = useState<Action | null>(null)
  const load = useCallback(() => {
    getSlowInterlocks(device.id).then((d) => { setData(d); setFailed(null) })
      .catch(() => setFailed('The interlocks could not be read.'))
  }, [device.id])
  useEffect(() => {
    load()
    const t = window.setInterval(load, 2000)
    return () => window.clearInterval(t)
  }, [load])

  // One card per valve or relay, its commands as rows.
  const groups = new Map<string, Action[]>()
  for (const a of data?.actions ?? []) groups.set(a.target, [...(groups.get(a.target) ?? []), a])

  return (
    <section className="grid gap-2">
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h2 className="font-semibold">{device.label}</h2>
        {data?.read_only && <span className="text-xs text-muted-foreground">Read only: no command is sent.</span>}
      </div>
      {failed && <p className="text-sm text-destructive">{failed}</p>}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 2xl:grid-cols-3">
        {Array.from(groups.entries()).map(([target, actions]) => (
          <Card key={target} className="min-w-0">
            <CardContent className="grid gap-3 p-4">
              <h3 className="font-medium">{target}</h3>
              {actions.map((a) => (
                <div key={a.id} className="grid gap-1.5">
                  <div className="flex items-center gap-2">
                    <span className="text-sm">{a.label}</span>
                    <StatusBadge className="ml-auto" state={!a.conditions.length ? 'off' : a.allowed ? 'ready' : 'warning'}
                                 label={!a.conditions.length ? 'No conditions' : a.allowed ? 'Allowed now' : 'Refused now'} />
                    {canEdit && (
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
      {canEdit && data && editing && (
        <InterlockEditor device={device} devices={devices} action={editing} requires={data.requires}
                         onClose={() => setEditing(null)} onSaved={(d) => { setData(d); setEditing(null) }} />
      )}
    </section>
  )
}
