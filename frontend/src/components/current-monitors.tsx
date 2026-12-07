'use client'

import { requestError } from '@/lib/request-error'
import { Switch } from '@/components/ui/switch'
import { useCallback, useEffect, useState } from 'react'
import { Plus, Pencil, Trash2 } from 'lucide-react'
import { useAccount } from '@/hooks/use-account'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { StatusBadge } from '@/components/ui/status-badge'
import { monitorStatus } from '@/lib/current-monitors'
import { watchedText } from '@/lib/slow-control'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useToast } from '@/components/ui/use-toast'
import { SchemaFields } from '@/components/schema-fields'
import {
  addCurrentMonitor, getCurrentModules, getCurrentMonitors, getSerialPorts, removeCurrentMonitor, getCurrentMonitorRules,
  setChargeSource, updateCurrentMonitor,
  type CurrentModuleInfo, type CurrentMonitor,
} from '@/lib/api'
import { BUILTIN_MODULES, moduleFormPayload, moduleFormProblem, moduleFormValues } from '@/lib/current-modules'
import { formatMonitorReading, monitorFields, monitorModules } from '@/lib/current-monitors'
import { serverMessage } from '@/lib/logbook'

/**
 * Every current this experiment reads, with the labels the shift gave them,
 * and which one the run's charge is integrated from. The charge source's
 * instrument is set up in its own card below; the others here.
 */
export function CurrentMonitors({ onChanged }: { onChanged?: () => void }) {
  const { toast } = useToast()
  // A viewer sees the monitors, not the controls the server would refuse.
  const { canOperate } = useAccount()
  const [list, setList] = useState<CurrentMonitor[]>([])
  const [running, setRunning] = useState(false)
  const [modules, setModules] = useState<CurrentModuleInfo[]>(BUILTIN_MODULES)
  const [editing, setEditing] = useState<CurrentMonitor | 'new' | null>(null)
  const [busy, setBusy] = useState(false)
  // A monitor alert rules watch: removed only once more asked.
  const [watched, setWatched] = useState<{ monitor: CurrentMonitor; message: string } | null>(null)

  // Why the list could not be read: an empty list would say "no current is read".
  const [loadError, setLoadError] = useState<string | null>(null)
  const load = useCallback(() => {
    getCurrentMonitors()
      .then((r) => { setList(r.monitors); setRunning(r.running); setLoadError(null) })
      .catch((e) => setLoadError(requestError(e, 'The monitors could not be read.')))
  }, [])
  useEffect(() => {
    load()
    getCurrentModules().then((r) => setModules(r.modules)).catch(() => {})
    const id = setInterval(load, 2000)
    return () => clearInterval(id)
  }, [load])

  const choose = async (m: CurrentMonitor) => {
    setBusy(true)
    try {
      const r = await setChargeSource(m.id)
      toast({ title: 'Charge source changed', description: r.message })
      load()
      onChanged?.()
    } catch (e) {
      toast({ title: 'Not changed', description: serverMessage(e, 'The server refused.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  const setStats = async (m: CurrentMonitor, on: boolean) => {
    try {
      await updateCurrentMonitor(m.id, { stats: on })
      load()
    } catch (e) {
      toast({ title: 'Not changed', description: serverMessage(e, 'The server refused.'), variant: 'destructive' })
    }
  }

  const remove = async (m: CurrentMonitor, force = false) => {
    try {
      // Asked first, so the expected answer is not a refused request.
      if (!force) {
        const rules = await getCurrentMonitorRules(m.id).catch(() => [] as string[])
        if (rules.length) {
          setWatched({ monitor: m, message: watchedText(rules) })
          return
        }
      }
      await removeCurrentMonitor(m.id, force)
      toast({ title: `${m.label} removed` })
      load()
    } catch (e) {
      const code = (e as { response?: { data?: { code?: string } } })?.response?.data?.code
      if (code === 'used_by_rules' && !force) {
        setWatched({ monitor: m, message: serverMessage(e, 'Alert rules watch it.') })
        return
      }
      toast({ title: 'Not removed', description: serverMessage(e, 'The server refused.'), variant: 'destructive' })
    }
  }

  return (
    <Card className="min-w-0">
      <CardHeader className="flex flex-row items-start justify-between gap-2 space-y-0">
        <div className="min-w-0">
          <CardTitle>Current monitors</CardTitle>
          <CardDescription>The run&apos;s charge is integrated from one of them.</CardDescription>
        </div>
        {canOperate && (
          <Button size="sm" variant="outline" className="shrink-0" onClick={() => setEditing('new')}>
            <Plus className="mr-1.5 h-4 w-4" />Add
          </Button>
        )}
      </CardHeader>
      <CardContent className="min-w-0">
        {loadError && (
          <p className="mb-2 text-sm text-destructive" role="alert">{loadError}</p>
        )}
        {list.length === 0 ? (
          !loadError && <p className="text-sm text-muted-foreground">No current is read. Add a monitor.</p>
        ) : (
          // The table scrolls inside the card on a phone, not the page.
          <div className="max-w-full overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-medium">Charge</th>
                  <th className="py-1 pr-3 font-medium">Label</th>
                  <th className="hidden py-1 pr-3 font-medium sm:table-cell">Module</th>
                  <th className="py-1 pr-3 font-medium">State</th>
                  <th className="py-1 pr-3 font-medium">Reading</th>
                  <th className="py-1 pr-3 font-medium" title="A column of stats.csv in every saved run">Stats</th>
                  <th className="py-1" />
                </tr>
              </thead>
              <tbody>
                {list.map((m) => (
                  <tr key={m.id} className="border-t">
                    <td className="py-1.5 pr-3">
                      <input type="radio" name="charge-source" aria-label={`Integrate the charge from ${m.label}`}
                             checked={m.is_charge_source} disabled={!canOperate || busy || running || m.is_charge_source}
                             title={running ? 'A run is going' : undefined}
                             onChange={() => void choose(m)} className="h-4 w-4 accent-primary" />
                    </td>
                    <td className="py-1.5 pr-3 font-medium">{m.label}</td>
                    <td className="hidden whitespace-nowrap py-1.5 pr-3 text-muted-foreground sm:table-cell">{m.module_label}</td>
                    <td className="py-1.5 pr-3">
                      <StatusBadge state={monitorStatus(m).state}
                                   label={monitorStatus(m).label}
                                   title={m.error ?? undefined} />
                    </td>
                    <td className="py-1.5 pr-3 font-mono tabular-nums">{formatMonitorReading(m)}</td>
                    <td className="py-1.5 pr-3">
                      {m.is_charge_source
                        ? <span className="text-xs text-muted-foreground" title="Every saved run logs it in current.txt">current.txt</span>
                        : <Switch checked={!!m.stats} aria-label={`${m.label} in stats.csv`} disabled={!canOperate}
                                  onCheckedChange={(on) => void setStats(m, on)} />}
                    </td>
                    <td className="whitespace-nowrap py-1.5 text-right">
                      {canOperate && <>
                      <Button size="icon" variant="ghost" className="h-8 w-8" aria-label={`Edit ${m.label}`}
                              onClick={() => setEditing(m)}>
                        <Pencil className="h-3.5 w-3.5" />
                      </Button>
                      {!m.is_charge_source && (
                        <ConfirmAction
                          trigger={
                            <Button size="icon" variant="ghost" className="h-8 w-8 text-destructive" aria-label={`Remove ${m.label}`}>
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          }
                          title={`Remove ${m.label}?`}
                          description={<p>Its readings stop. Logs of past runs are kept.</p>}
                          confirmLabel="Remove"
                          onConfirm={() => remove(m)}
                        />
                      )}
                      </>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {watched && (
          <ConfirmAction
            open onOpenChange={(open) => { if (!open) setWatched(null) }}
            title={`Remove ${watched.monitor.label}?`}
            description={<p>{watched.message} The rule will have nothing to watch.</p>}
            confirmLabel="Remove anyway"
            onConfirm={() => { const m = watched.monitor; setWatched(null); return remove(m, true) }}
          />
        )}
        {running && list.length > 1 && (
          <p className="mt-2 text-xs text-muted-foreground">The charge source can be changed once the run has stopped.</p>
        )}
      </CardContent>
      {editing && (
        <MonitorDialog monitor={editing === 'new' ? null : editing} modules={modules}
                       onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load(); onChanged?.() }} />
      )}
    </Card>
  )
}

function MonitorDialog({ monitor, modules, onClose, onSaved }: {
  monitor: CurrentMonitor | null
  modules: CurrentModuleInfo[]
  onClose: () => void
  onSaved: () => void
}) {
  const { toast } = useToast()
  const offered = monitorModules(modules)
  const [label, setLabel] = useState(monitor?.label ?? '')
  const [type, setType] = useState(monitor?.module_type ?? offered[0]?.key ?? 'rbd9103')
  const [ports, setPorts] = useState<string[]>([])
  const fields = monitorFields(type, modules, ports)
  const [values, setValues] = useState<Record<string, string | boolean>>(() => moduleFormValues(fields, monitor?.settings))
  const [saving, setSaving] = useState(false)
  // The charge source's instrument is set in its own card: here only its label.
  const labelOnly = !!monitor?.is_charge_source

  useEffect(() => {
    getSerialPorts().then((r: { ports?: { device: string }[] } | { device: string }[]) => {
      const list = Array.isArray(r) ? r : r.ports ?? []
      setPorts(list.map((p) => p.device).filter(Boolean))
    }).catch(() => {})
  }, [])
  // A new type: the form starts from its defaults (or the monitor's settings).
  useEffect(() => {
    setValues(moduleFormValues(monitorFields(type, modules, ports), monitor && monitor.module_type === type ? monitor.settings : undefined))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [type])
  // The port list arriving fills only what is still empty: what was typed meanwhile stays.
  useEffect(() => {
    if (!ports.length) return
    const defaults = moduleFormValues(monitorFields(type, modules, ports), monitor && monitor.module_type === type ? monitor.settings : undefined)
    setValues((v) => {
      const next = { ...v }
      for (const [k, d] of Object.entries(defaults)) if (next[k] === undefined || next[k] === '') next[k] = d
      return next
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ports.length])

  const problem = !label.trim() ? 'Give it a label.' : labelOnly ? null : moduleFormProblem(fields, values)

  const save = async () => {
    if (problem) return
    setSaving(true)
    try {
      if (monitor) {
        await updateCurrentMonitor(monitor.id, labelOnly
          ? { label: label.trim() }
          : { label: label.trim(), settings: moduleFormPayload(fields, values) })
      } else {
        await addCurrentMonitor({ label: label.trim(), module_type: type, settings: moduleFormPayload(fields, values) })
      }
      toast({ title: monitor ? 'Monitor saved' : `${label.trim()} added` })
      onSaved()
    } catch (e) {
      toast({ title: 'Not saved', description: serverMessage(e, 'The server refused.'), variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{monitor ? `Edit ${monitor.label}` : 'Add a current monitor'}</DialogTitle>
          <DialogDescription>
            {labelOnly ? 'Used for the charge: its instrument is set below the list.' : 'Read alongside the charge source and kept with the monitored values.'}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor="monitor-label">Label</Label>
            <Input id="monitor-label" value={label} maxLength={40} placeholder="Collimator left"
                   onChange={(e) => setLabel(e.target.value)} />
          </div>
          {!labelOnly && (
            <>
              <div className="grid gap-1.5">
                <Label htmlFor="monitor-type">Module</Label>
                <Select value={type} onValueChange={setType} disabled={!!monitor}>
                  <SelectTrigger id="monitor-type"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {offered.map((m) => <SelectItem key={m.key} value={m.key}>{m.description || m.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <SchemaFields schema={fields} values={values} idPrefix={`monitor-${type}`}
                            onChange={(key, value) => setValues((v) => ({ ...v, [key]: value }))} />
            </>
          )}
          {problem && label.trim() && <p className="text-xs text-destructive">{problem}</p>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button onClick={() => void save()} disabled={saving || !!problem}>{saving ? 'Saving…' : monitor ? 'Save' : 'Add'}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
