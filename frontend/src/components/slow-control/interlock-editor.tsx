'use client'

import { useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { putSlowInterlocks, type SlowDevice, type SlowInterlocks, type SlowRule } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'
import { conditionRows, rowProblem, withConditions, type ConditionRow } from '@/lib/slow-control'

const OWN = '__own'
const RUN = '__run'
const OP_WORDS: Record<ConditionRow['op'], string> = { is: 'is', is_not: 'is not', below: 'below', above: 'above' }
const WORDS = ['Closed', 'Open', 'OK', 'Not OK', 'On', 'Off']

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
  const [rows, setRows] = useState<ConditionRow[]>(() => conditionRows(requires, action.id))
  const [saving, setSaving] = useState(false)
  const change = (i: number, part: Partial<ConditionRow>) => setRows((all) => all.map((r, j) => (j === i ? { ...r, ...part } : r)))
  const problem = rows.map(rowProblem).find(Boolean) ?? null

  const save = async () => {
    setSaving(true)
    try {
      onSaved(await putSlowInterlocks(device.id, withConditions(requires, action.id, rows)))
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
          {rows.length === 0 && <p className="text-sm text-muted-foreground">No conditions: always allowed.</p>}
          {rows.map((row, i) => {
            const target = row.device ? devices.find((d) => d.label === row.device) : device
            const readings = target?.readings ?? []
            const reading = readings.find((r) => r.id === row.reading)
            const numeric = row.op === 'below' || row.op === 'above'
            return (
              <div key={i} className="grid gap-2 rounded-md border p-2">
                <div className="grid gap-2 sm:grid-cols-[10rem_minmax(0,1fr)_7rem_8rem_auto]">
                  <Select value={row.kind === 'run' ? RUN : row.device || OWN}
                          onValueChange={(v) => change(i, v === RUN ? { kind: 'run' } : { kind: 'reading', device: v === OWN ? '' : v, reading: '' })}>
                    <SelectTrigger aria-label="Device"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value={OWN}>{device.label}</SelectItem>
                      {devices.filter((d) => d.id !== device.id).map((d) => <SelectItem key={d.id} value={d.label}>{d.label}</SelectItem>)}
                      <SelectItem value={RUN}>The run</SelectItem>
                    </SelectContent>
                  </Select>
                  {row.kind === 'run' ? (
                    <p className="self-center text-sm sm:col-span-3">is not going (nor starting or stopping)</p>
                  ) : (
                    <>
                      <Select value={row.reading || undefined} onValueChange={(v) => change(i, { reading: v })}>
                        <SelectTrigger aria-label="Reading"><SelectValue placeholder="Reading" /></SelectTrigger>
                        <SelectContent>
                          {readings.map((r) => <SelectItem key={r.id} value={r.id}>{r.label}</SelectItem>)}
                        </SelectContent>
                      </Select>
                      <Select value={row.op} onValueChange={(v) => change(i, { op: v as ConditionRow['op'] })}>
                        <SelectTrigger aria-label="Test"><SelectValue /></SelectTrigger>
                        <SelectContent>
                          {(Object.keys(OP_WORDS) as ConditionRow['op'][]).map((op) => <SelectItem key={op} value={op}>{OP_WORDS[op]}</SelectItem>)}
                        </SelectContent>
                      </Select>
                      <div className="flex items-center gap-1">
                        <Input aria-label="Value" value={row.value} list={numeric ? undefined : 'sc-words'}
                               inputMode={numeric ? 'decimal' : undefined} placeholder={numeric ? '1e-2' : 'Closed'}
                               onChange={(e) => change(i, { value: e.target.value })} />
                        {numeric && reading?.unit && <span className="text-xs text-muted-foreground">{reading.unit}</span>}
                      </div>
                    </>
                  )}
                  <Button size="icon" variant="ghost" aria-label="Remove this condition"
                          onClick={() => setRows((all) => all.filter((_, j) => j !== i))}>
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </div>
                <Input aria-label="Why" placeholder="Why (shown when refused)" value={row.message} maxLength={200}
                       onChange={(e) => change(i, { message: e.target.value })} />
              </div>
            )
          })}
          <datalist id="sc-words">{WORDS.map((w) => <option key={w} value={w} />)}</datalist>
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
