'use client'

import { useId } from 'react'
import { Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type { SlowDevice } from '@/lib/api'
import type { ConditionRow } from '@/lib/slow-control'

const OWN = '__own'
const RUN = '__run'
const OP_WORDS: Record<ConditionRow['op'], string> = { is: 'is', is_not: 'is not', below: 'below', above: 'above' }
const WORDS = ['Closed', 'Open', 'OK', 'Not OK', 'On', 'Off']

/** A reading suits a test: a number for below / above, a state for is / is not. */
const suits = (kind: string, op: ConditionRow['op']) => (op === 'below' || op === 'above' ? kind !== 'state' : kind === 'state')

/**
 * One condition: a device (this one, another, or the run), one of its
 * readings that suits the test, the test and its value. Shared by the
 * interlocks (what must hold) and the trips (what fires them).
 */
export function ConditionFields({ row, device, devices, allowRun, onChange, onRemove }: {
  row: ConditionRow
  device: SlowDevice
  devices: SlowDevice[]
  allowRun: boolean
  onChange: (part: Partial<ConditionRow>) => void
  onRemove: () => void
}) {
  const target = row.device ? devices.find((d) => d.label === row.device) : device
  const readings = (target?.readings ?? []).filter((r) => suits(r.kind, row.op))
  const reading = target?.readings.find((r) => r.id === row.reading)
  const numeric = row.op === 'below' || row.op === 'above'
  // The words this reading shows, when its device names them; none before a reading is chosen.
  const words = !reading ? [] : reading.words?.length ? reading.words : WORDS
  const now = typeof reading?.value === 'string' && words.includes(reading.value) ? reading.value : words[0]
  const listId = useId()
  return (
    <div className="grid gap-2 sm:grid-cols-[10rem_minmax(0,1fr)_7rem_8rem_auto]">
      <Select value={row.kind === 'run' ? RUN : row.device || OWN}
              onValueChange={(v) => onChange(v === RUN ? { kind: 'run' } : { kind: 'reading', device: v === OWN ? '' : v, reading: '' })}>
        <SelectTrigger aria-label="Device"><SelectValue /></SelectTrigger>
        <SelectContent>
          <SelectItem value={OWN}>{device.label}</SelectItem>
          {devices.filter((d) => d.id !== device.id).map((d) => <SelectItem key={d.id} value={d.label}>{d.label}</SelectItem>)}
          {allowRun && <SelectItem value={RUN}>The run</SelectItem>}
        </SelectContent>
      </Select>
      {row.kind === 'run' ? (
        <p className="self-center text-sm sm:col-span-3">is not going (nor starting or stopping)</p>
      ) : (
        <>
          <Select value={row.reading || undefined} onValueChange={(v) => onChange({ reading: v })}>
            <SelectTrigger aria-label="Reading"><SelectValue placeholder={readings.length ? 'Reading' : 'None suits'} /></SelectTrigger>
            <SelectContent>
              {readings.map((r) => <SelectItem key={r.id} value={r.id}>{r.label}</SelectItem>)}
            </SelectContent>
          </Select>
          <Select value={row.op} onValueChange={(v) => {
            const op = v as ConditionRow['op']
            // A reading that does not suit the new test is dropped, not kept wrong.
            onChange({ op, ...(reading && !suits(reading.kind, op) ? { reading: '', value: '' } : {}) })
          }}>
            <SelectTrigger aria-label="Test"><SelectValue /></SelectTrigger>
            <SelectContent>
              {(Object.keys(OP_WORDS) as ConditionRow['op'][]).map((op) => <SelectItem key={op} value={op}>{OP_WORDS[op]}</SelectItem>)}
            </SelectContent>
          </Select>
          <div className="flex items-center gap-1">
            <Input aria-label="Value" value={row.value} list={numeric ? undefined : listId}
                   inputMode={numeric ? 'decimal' : undefined} placeholder={numeric ? '1e-2' : now}
                   onChange={(e) => onChange({ value: e.target.value })} />
            {numeric && reading?.unit && <span className="text-xs text-muted-foreground">{reading.unit}</span>}
          </div>
        </>
      )}
      <Button size="icon" variant="ghost" aria-label="Remove this condition" onClick={onRemove}>
        <Trash2 className="h-4 w-4" />
      </Button>
      <datalist id={listId}>{words.map((w) => <option key={w} value={w} />)}</datalist>
    </div>
  )
}
