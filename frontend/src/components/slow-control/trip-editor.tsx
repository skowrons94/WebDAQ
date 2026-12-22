'use client'

import { useState } from 'react'
import { Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { getSlowInterlocks, putSlowProtect, type SlowDevice, type SlowInterlocks, type SlowTripRule } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'
import { conditionRows, rowProblem, withConditions, type ConditionRow } from '@/lib/slow-control'
import { ConditionFields } from './condition-fields'

/**
 * One trip: the command it sends (only one that releases a relay), the
 * conditions that fire it (any one is enough), and how long a lost reading
 * waits before it fires too (0: it is announced, nothing closes). `index`
 * null: a new trip.
 */
export function TripEditor({ device, devices, data, index, onClose, onSaved }: {
  device: SlowDevice
  devices: SlowDevice[]
  data: SlowInterlocks
  index: number | null
  onClose: () => void
  onSaved: (data: SlowInterlocks) => void
}) {
  const { toast } = useToast()
  // Kept as it was when opened: the list may change under it (see save).
  const [rule] = useState<SlowTripRule | null>(() => (index === null ? null : data.protect[index]))
  const [action, setAction] = useState(rule?.action ?? data.safe_actions.find((a) => !data.protect.some((r) => r.action === a.id))?.id ?? '')
  const [rows, setRows] = useState<ConditionRow[]>(() =>
    rule ? conditionRows([{ action: rule.action, when: rule.when }], rule.action).map((r) => ({ ...r, message: '' })) : [])
  const [lost, setLost] = useState(rule?.lost_s ?? 10)
  const [message, setMessage] = useState(rule?.message ?? '')
  const [saving, setSaving] = useState(false)
  const problem = !action ? 'Choose what it releases.' : !rows.length ? 'Add a condition that fires it.'
    : rows.map(rowProblem).find(Boolean) ?? null
  const change = (i: number, part: Partial<ConditionRow>) => setRows((all) => all.map((r, j) => (j === i ? { ...r, ...part } : r)))

  const save = async (remove = false) => {
    const when = withConditions([], action, rows)[0]?.when ?? []
    const mine: SlowTripRule = { action, when, lost_s: lost, ...(message.trim() ? { message: message.trim() } : {}) }
    setSaving(true)
    try {
      // The list as it is now (another page may have changed it), the trip as
      // it was when opened found again in it: never another one, nothing lost.
      const now = (await getSlowInterlocks(device.id)).protect
      const at = rule ? now.findIndex((r) => JSON.stringify(r) === JSON.stringify(rule)) : -1
      if (rule && at < 0) {
        toast({ title: 'Not saved', description: 'This trip was changed meanwhile: close and open it again.', variant: 'destructive' })
        return
      }
      const protect = remove ? now.filter((_, j) => j !== at)
        : rule === null ? [...now, mine] : now.map((r, j) => (j === at ? mine : r))
      onSaved(await putSlowProtect(device.id, protect))
      toast({ title: remove ? 'Trip removed' : 'Trip saved' })
    } catch (error) {
      toast({ title: 'Not saved', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>{index === null ? 'New trip' : 'Trip'}</DialogTitle>
          <DialogDescription>Sent by WebDAQ by itself when any condition holds. A trip only releases a relay: its state without power.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <div className="grid gap-1.5">
            <Label>Releases</Label>
            <Select value={action || undefined} onValueChange={setAction}>
              <SelectTrigger aria-label="Releases"><SelectValue placeholder="Valve or relay" /></SelectTrigger>
              {/* One trip per output: the ones that have one already are not offered. */}
              <SelectContent>{data.safe_actions.filter((a) => a.id === rule?.action || !data.protect.some((r) => r.action === a.id))
                .map((a) => <SelectItem key={a.id} value={a.id}>{a.label}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <p className="text-sm font-medium">When any of these holds</p>
          {rows.map((row, i) => (
            <div key={i} className="rounded-md border p-2">
              <ConditionFields row={row} device={device} devices={devices} allowRun={false}
                               onChange={(part) => change(i, part)} onRemove={() => setRows((all) => all.filter((_, j) => j !== i))} />
            </div>
          ))}
          <Button variant="outline" size="sm" className="justify-self-start"
                  onClick={() => setRows((all) => [...all, { kind: 'reading', device: '', reading: '', op: 'above', value: '', message: '' }])}>
            <Plus className="mr-1.5 h-4 w-4" />Condition
          </Button>
          <div className="grid items-start gap-3 sm:grid-cols-[12rem_minmax(0,1fr)]">
            <div className="grid gap-1.5">
              <Label htmlFor="sc-lost">A reading lost for (s)</Label>
              <NumericInput id="sc-lost" min={0} max={600} step={1} value={lost} onValueChange={setLost} />
              <p className="text-xs text-muted-foreground">{lost ? 'then it fires too' : '0: announced, nothing released'}</p>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="sc-why">Why (in the alert)</Label>
              <Input id="sc-why" value={message} maxLength={200} onChange={(e) => setMessage(e.target.value)} />
            </div>
          </div>
          {problem && <p className="text-sm text-destructive">{problem}</p>}
        </div>
        <DialogFooter className="gap-2 sm:justify-between">
          {index !== null ? (
            <ConfirmAction
              trigger={<Button variant="destructiveOutline" disabled={saving}>Remove trip</Button>}
              title="Remove this trip?" description="Nothing will be released by itself for these conditions any more."
              confirmLabel="Remove trip" onConfirm={() => save(true)} />
          ) : <span />}
          <div className="flex gap-2">
            <Button variant="outline" onClick={onClose}>Cancel</Button>
            <Button onClick={() => void save()} disabled={saving || !!problem}>{saving ? 'Saving…' : 'Save'}</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
