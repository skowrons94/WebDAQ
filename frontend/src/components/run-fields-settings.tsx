'use client'

import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, Loader2, Plus, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Checkbox } from '@/components/ui/checkbox'
import { Card, CardContent } from '@/components/ui/card'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { getRunFields, setRunFields, type RunField, type RunFieldType, type RunType } from '@/lib/api'
import { keyFromLabel, typeValueFromLabel } from '@/lib/run-parameters'

const TYPE_LABEL: Record<RunFieldType, string> = { number: 'Number', text: 'Text', choice: 'Choice' }

/** A row being edited: `choices` as typed, and whether runs may already carry its key. */
type Row = Omit<RunField, 'choices'> & { choices: string; saved: boolean; keyTouched: boolean }

const toRow = (field: RunField): Row => ({
  ...field, unit: field.unit ?? '', description: field.description ?? '', term: field.term ?? '',
  choices: (field.choices ?? []).join(', '), saved: true, keyTouched: true,
})

const toField = (row: Row): RunField => ({
  key: row.key.trim(),
  label: row.label.trim(),
  type: row.type,
  unit: row.type === 'number' ? row.unit?.trim() || undefined : undefined,
  choices: row.type === 'choice' ? row.choices.split(',').map((c) => c.trim()).filter(Boolean) : undefined,
  description: row.description?.trim() || undefined,
  term: row.term?.trim() || undefined,
  carry_over: row.carry_over,
})

/** A run type being edited; `saved`: runs may already carry its value. */
type TypeRow = RunType & { saved: boolean; valueTouched: boolean }

/**
 * Settings → Run parameters: the kinds of run this experiment tells apart, and
 * what it records with each run besides its name and type.
 *
 * It belongs to the working directory, so another experiment has its own list.
 */
export function RunFieldsSettings() {
  const { toast } = useToast()
  const { canOperate } = useAccount()
  const queryClient = useQueryClient()

  const [rows, setRows] = useState<Row[] | null>(null)
  const [types, setTypes] = useState<TypeRow[]>([])
  const [failed, setFailed] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)

  useEffect(() => {
    getRunFields()
      .then((data) => {
        setTypes(data.run_types.map((t) => ({ ...t, saved: true, valueTouched: true })))
        setRows(data.fields.map(toRow))
      })
      .catch(() => setFailed('The run parameters could not be loaded.'))
  }, [])

  const change = (index: number, patch: Partial<Row>) => {
    setDirty(true)
    setRows((all) => all!.map((row, i) => {
      if (i !== index) return row
      const next = { ...row, ...patch }
      // Until someone types a key, it follows the label. A saved key never
      // follows: runs already carry it.
      if ('label' in patch && !row.saved && !row.keyTouched) next.key = keyFromLabel(patch.label ?? '')
      return next
    }))
  }

  const move = (index: number, by: number) => {
    setDirty(true)
    setRows((all) => {
      const next = [...all!]
      const [row] = next.splice(index, 1)
      next.splice(index + by, 0, row)
      return next
    })
  }

  const add = () => {
    setDirty(true)
    setRows((all) => [...all!, {
      key: '', label: '', type: 'number', unit: '', choices: '', description: '', term: '',
      carry_over: true, saved: false, keyTouched: false,
    }])
  }

  async function handleSave() {
    if (!rows) return
    try {
      setSaving(true)
      const saved = await setRunFields({
        fields: rows.map(toField),
        run_types: types.map((t) => ({ value: t.value.trim(), label: t.label.trim(), beam: t.beam })),
      })
      setRows(saved.fields.map(toRow))
      setTypes(saved.run_types.map((t) => ({ ...t, saved: true, valueTouched: true })))
      setDirty(false)
      // The run panel and the Logbook read the list through this query.
      queryClient.invalidateQueries({ queryKey: ['run-fields'] })
      toast({ title: 'Run types and parameters saved', description: 'They apply from the next run. Runs already taken keep what they recorded.' })
    } catch (error) {
      const message = (error as { response?: { data?: { message?: string } } })?.response?.data?.message
      toast({ title: 'Not saved', description: message || 'The server did not accept the list.', variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (rows === null) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading the run parameters…
      </p>
    )
  }

  const changeType = (index: number, patch: Partial<TypeRow>) => {
    setDirty(true)
    setTypes((all) => all.map((row, i) => {
      if (i !== index) return row
      const next = { ...row, ...patch }
      if ('label' in patch && !row.saved && !row.valueTouched) next.value = typeValueFromLabel(patch.label ?? '')
      return next
    }))
  }

  return (
    <>
    <Card>
      <CardContent className="space-y-4 pt-6">
        <div>
          <h3 className="text-sm font-semibold">Run types</h3>
          <p className="text-sm text-muted-foreground">
            The kinds of run this experiment tells apart. A run is given one when it starts; the
            Logbook filters by it.
          </p>
        </div>
        <ul className="space-y-2">
          {types.map((type, index) => (
            <li key={index} className="grid items-end gap-3 rounded-md border p-3 sm:grid-cols-[1fr_1fr_auto_auto]">
              <div className="space-y-1.5">
                <Label htmlFor={`run-type-${index}-label`}>Label</Label>
                <Input id={`run-type-${index}-label`} value={type.label} disabled={!canOperate}
                  onChange={(e) => changeType(index, { label: e.target.value })} placeholder="Long run" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={`run-type-${index}-value`}>Recorded as</Label>
                <Input id={`run-type-${index}-value`} value={type.value} className="font-mono"
                  disabled={type.saved || !canOperate}
                  title={type.saved ? 'Fixed: runs may already carry it.' : undefined}
                  onChange={(e) => changeType(index, { value: e.target.value, valueTouched: true })} />
              </div>
              <div className="flex h-10 items-center gap-2">
                <Checkbox id={`run-type-${index}-beam`} checked={type.beam} disabled={!canOperate}
                  onCheckedChange={(checked) => changeType(index, { beam: checked === true })} />
                <Label htmlFor={`run-type-${index}-beam`} className="font-normal">Beam on target</Label>
              </div>
              {canOperate && (
                <Button variant="ghost" size="sm" className="h-10 text-destructive" disabled={types.length === 1}
                  onClick={() => { setDirty(true); setTypes((all) => all.filter((_, i) => i !== index)) }}
                  aria-label={`Remove ${type.label || 'this run type'}`}>
                  <Trash2 className="h-4 w-4" />
                </Button>
              )}
            </li>
          ))}
        </ul>
        {canOperate && (
          <Button variant="outline" onClick={() => {
            setDirty(true)
            setTypes((all) => [...all, { value: '', label: '', beam: true, saved: false, valueTouched: false }])
          }}>
            <Plus className="mr-1.5 h-4 w-4" />
            Add a run type
          </Button>
        )}
        <p className="text-xs text-muted-foreground">
          &ldquo;Beam on target&rdquo; off marks runs taken without beam, such as a background: the
          logbook entry of such a run says so.
        </p>
      </CardContent>
    </Card>

    <Card>
      <CardContent className="space-y-4 pt-6">
        <h3 className="text-sm font-semibold">Run parameters</h3>
        <p className="text-sm text-muted-foreground">
          Every run has a name and a type. These are recorded with it as well, asked for when a
          run starts and shown in the Logbook. Each value is stored together with its label, unit
          and description, in the database and in the run directory&apos;s <code>metadata.json</code>,
          so a run still says what its numbers are after this list changes.
        </p>

        {rows.length === 0 && (
          <p className="rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground">
            This experiment records no run parameters.
          </p>
        )}

        <ul className="space-y-3">
          {rows.map((row, index) => {
            const id = `run-field-${index}`
            return (
              <li key={index} className="rounded-md border p-3">
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="space-y-1.5">
                    <Label htmlFor={`${id}-label`}>Label</Label>
                    <Input id={`${id}-label`} value={row.label} disabled={!canOperate}
                      onChange={(e) => change(index, { label: e.target.value })} placeholder="Gas pressure" />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor={`${id}-type`}>Type</Label>
                    <Select value={row.type} disabled={!canOperate}
                      onValueChange={(value) => change(index, { type: value as RunFieldType })}>
                      <SelectTrigger id={`${id}-type`}><SelectValue /></SelectTrigger>
                      <SelectContent>
                        {(Object.keys(TYPE_LABEL) as RunFieldType[]).map((t) => (
                          <SelectItem key={t} value={t}>{TYPE_LABEL[t]}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  {row.type === 'number' && (
                    <div className="space-y-1.5">
                      <Label htmlFor={`${id}-unit`}>Unit</Label>
                      <Input id={`${id}-unit`} value={row.unit ?? ''} disabled={!canOperate}
                        onChange={(e) => change(index, { unit: e.target.value })} placeholder="mbar" />
                    </div>
                  )}
                  {row.type === 'choice' && (
                    <div className="space-y-1.5">
                      <Label htmlFor={`${id}-choices`}>Choices</Label>
                      <Input id={`${id}-choices`} value={row.choices} disabled={!canOperate}
                        onChange={(e) => change(index, { choices: e.target.value })} placeholder="p, alpha" />
                    </div>
                  )}
                  <div className="space-y-1.5">
                    <Label htmlFor={`${id}-key`}>Key</Label>
                    <Input id={`${id}-key`} value={row.key} disabled={row.saved || !canOperate} className="font-mono"
                      onChange={(e) => change(index, { key: e.target.value, keyTouched: true })}
                      aria-describedby={`${id}-key-hint`} />
                    <p id={`${id}-key-hint`} className="text-xs text-muted-foreground">
                      {row.saved ? 'Fixed: runs may already carry it.' : 'What files and programs call it.'}
                    </p>
                  </div>
                  <div className="space-y-1.5 sm:col-span-2">
                    <Label htmlFor={`${id}-description`}>Description</Label>
                    <Input id={`${id}-description`} value={row.description ?? ''} disabled={!canOperate}
                      onChange={(e) => change(index, { description: e.target.value })}
                      placeholder="What exactly is measured, and where" />
                  </div>
                  <div className="space-y-1.5 sm:col-span-2">
                    <Label htmlFor={`${id}-term`}>Vocabulary term (optional)</Label>
                    <Input id={`${id}-term`} value={row.term ?? ''} disabled={!canOperate}
                      onChange={(e) => change(index, { term: e.target.value })}
                      placeholder="https://… the address of this quantity in a shared vocabulary" />
                  </div>
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <Checkbox id={`${id}-carry`} checked={row.carry_over} disabled={!canOperate}
                    onCheckedChange={(checked) => change(index, { carry_over: checked === true })} />
                  <Label htmlFor={`${id}-carry`} className="font-normal">Start the next run with the last value</Label>
                  {canOperate && (
                    <div className="ml-auto flex gap-1">
                      <Button variant="ghost" size="sm" className="h-9" disabled={index === 0}
                        onClick={() => move(index, -1)} aria-label={`Move ${row.label || 'this parameter'} up`}>
                        <ArrowUp className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="sm" className="h-9" disabled={index === rows.length - 1}
                        onClick={() => move(index, 1)} aria-label={`Move ${row.label || 'this parameter'} down`}>
                        <ArrowDown className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="sm" className="h-9 text-destructive"
                        onClick={() => { setDirty(true); setRows((all) => all!.filter((_, i) => i !== index)) }}
                        aria-label={`Remove ${row.label || 'this parameter'}`}>
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  )}
                </div>
              </li>
            )
          })}
        </ul>

        {canOperate && (
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" onClick={add}>
              <Plus className="mr-1.5 h-4 w-4" />
              Add a parameter
            </Button>
            <Button onClick={handleSave} disabled={saving || !dirty}>
              {saving ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : null}
              Save
            </Button>
            {dirty && <span className="text-sm text-muted-foreground">Not saved yet.</span>}
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          Removing a parameter stops asking for it; runs that recorded it keep it.
        </p>
      </CardContent>
    </Card>
    </>
  )
}
