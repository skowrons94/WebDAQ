'use client'

import { useState } from 'react'
import { Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useToast } from '@/components/ui/use-toast'
import { getSlowInterlocks, putSlowInterlocks, type SlowDevice, type SlowInterlocks, type SlowRule } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'
import { conditionRows, rowProblem, withConditions, type ConditionRow } from '@/lib/slow-control'
import { ConditionFields } from './condition-fields'


/** The conditions of one command: added, changed, removed; saved together. */
export function InterlockEditor({ device, devices, action, requires, onClose, onSaved }: {
  device: SlowDevice
  devices: SlowDevice[]
  action: SlowInterlocks['actions'][number]
  requires: SlowRule[]
  onClose: () => void
  onSaved: (data: SlowInterlocks) => void
}) {
  const { toast } = useToast()
  // The rules as they were when the editor opened (the page's copy refreshes under it).
  const [opened] = useState(() => requires)
  const [rows, setRows] = useState<ConditionRow[]>(() => conditionRows(requires, action.id))
  const [saving, setSaving] = useState(false)
  const change = (i: number, part: Partial<ConditionRow>) => setRows((all) => all.map((r, j) => (j === i ? { ...r, ...part } : r)))
  const problem = rows.map(rowProblem).find(Boolean) ?? null

  const save = async () => {
    setSaving(true)
    try {
      // The rules as they are now: another command's changed meanwhile are kept;
      // this command's changed meanwhile is not overwritten.
      const now = (await getSlowInterlocks(device.id)).requires
      if (JSON.stringify(conditionRows(now, action.id)) !== JSON.stringify(conditionRows(opened, action.id))) {
        toast({ title: 'Not saved', description: 'These conditions were changed meanwhile: close and open them again.', variant: 'destructive' })
        return
      }
      onSaved(await putSlowInterlocks(device.id, withConditions(now, action.id, rows)))
      toast({ title: `${action.target}: ${action.label} saved` })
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
          <DialogTitle>{action.target}: {action.label}</DialogTitle>
          <DialogDescription>Sent only when every condition holds. A value that is not known refuses.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          {action.id.endsWith('_cycle') && (
            <p className="text-sm text-muted-foreground">A power cycle also obeys the conditions of switching off and on.</p>
          )}
          {rows.length === 0 && !action.id.endsWith('_cycle') && <p className="text-sm text-muted-foreground">No conditions: always allowed.</p>}
          {rows.map((row, i) => (
            <div key={i} className="grid gap-2 rounded-md border p-2">
              <ConditionFields row={row} device={device} devices={devices} allowRun
                               onChange={(part) => change(i, part)} onRemove={() => setRows((all) => all.filter((_, j) => j !== i))} />
              <Input aria-label="Why" placeholder="Why (shown when refused)" value={row.message} maxLength={200}
                     onChange={(e) => change(i, { message: e.target.value })} />
            </div>
          ))}
          <Button variant="outline" size="sm" className="justify-self-start"
                  onClick={() => setRows((all) => [...all, { kind: 'reading', device: '', reading: '', op: 'is', value: '', message: '' }])}>
            <Plus className="mr-1.5 h-4 w-4" />Condition
          </Button>
          {problem && <p className="text-sm text-destructive">{problem}</p>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button onClick={() => void save()} disabled={saving || !!problem}>{saving ? 'Saving…' : 'Save'}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
