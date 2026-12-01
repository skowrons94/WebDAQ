'use client'

import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, Loader2, Plus, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useToast } from '@/components/ui/use-toast'
import { getLogbookTypes, setLogbookTypes } from '@/lib/api'
import { dotClass, serverMessage, type LogbookSettings, type LogbookType } from '@/lib/logbook'
import { TypeBadge } from './type-badge'

/** A type being edited. `value` is empty for one not saved yet: the server makes it from the name. */
type Row = LogbookType

const SELECT = 'flex h-10 w-full rounded-md border border-input bg-background px-2 text-sm'

/**
 * Settings → Entry types: the kinds of entry this experiment's logbook
 * tells apart — their names and colours, and which can be marked done — and
 * the largest file an entry may carry. Saved with the experiment
 * (conf/logbook.json) and part of the template for new experiments.
 */
export function LogbookTypesSettings() {
  const { toast } = useToast()
  const queryClient = useQueryClient()
  const [settings, setSettings] = useState<LogbookSettings | null>(null)
  const [rows, setRows] = useState<Row[]>([])
  const [maxMb, setMaxMb] = useState('20')
  const [failed, setFailed] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)

  const take = (data: LogbookSettings) => {
    setSettings(data)
    setRows(data.types)
    setMaxMb(String(data.max_attachment_mb))
    setDirty(false)
  }
  useEffect(() => {
    getLogbookTypes().then(take).catch(() => setFailed('The entry types could not be loaded.'))
  }, [])

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (!settings) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading the entry types…
      </p>
    )
  }
  const canManage = settings.can_manage

  const change = (index: number, patch: Partial<Row>) => {
    setDirty(true)
    setRows((all) => all.map((row, i) => i === index ? { ...row, ...patch } : row))
  }
  const move = (index: number, by: number) => {
    setDirty(true)
    setRows((all) => {
      const next = [...all]
      const [row] = next.splice(index, 1)
      next.splice(index + by, 0, row)
      return next
    })
  }

  const mb = Number(maxMb)
  const mbProblem = !Number.isInteger(mb) || mb < 1 || mb > settings.max_attachment_mb_limit
  const nameless = rows.some((row) => !row.label.trim())

  async function save() {
    try {
      setSaving(true)
      take(await setLogbookTypes({
        types: rows.map((row) => ({ ...(row.value ? { value: row.value } : {}), label: row.label.trim(),
                                    color: row.color, trackable: row.trackable })),
        max_attachment_mb: mb,
      }))
      queryClient.invalidateQueries({ queryKey: ['logbook-types'] })
      toast({ title: 'Entry types saved', description: 'Entries already written keep what they were written as.' })
    } catch (error) {
      toast({ title: 'Not saved', description: serverMessage(error, 'The server did not accept the list.'), variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardContent className="space-y-4 pt-6">
        <p className="text-sm text-muted-foreground">
          The first is offered for a new entry. Renaming a type renames it on entries already
          written; removing one leaves those entries as they are.
        </p>
        <ul className="space-y-2">
          {rows.map((row, index) => (
            <li key={index} className="flex flex-wrap items-end gap-3 rounded-md border p-3">
              <div className="min-w-[12rem] flex-1 space-y-1.5">
                <Label htmlFor={`lb-type-${index}-label`} className="flex items-center gap-2">
                  Name
                  {row.label.trim() && <TypeBadge label={row.label.trim()} color={row.color} />}
                </Label>
                <Input id={`lb-type-${index}-label`} value={row.label} maxLength={40} disabled={!canManage}
                       placeholder="e.g. Vacuum" onChange={(e) => change(index, { label: e.target.value })} />
              </div>
              <div className="w-36 space-y-1.5">
                <Label htmlFor={`lb-type-${index}-color`}>Colour</Label>
                <div className="flex items-center gap-2">
                  <span className={`h-4 w-4 shrink-0 rounded-full ${dotClass(row.color)}`} aria-hidden="true" />
                  <select id={`lb-type-${index}-color`} value={row.color} disabled={!canManage} className={SELECT}
                          onChange={(e) => change(index, { color: e.target.value })}>
                    {settings.colors.map((color) => <option key={color} value={color}>{color}</option>)}
                  </select>
                </div>
              </div>
              <div className="flex h-10 items-center gap-2">
                <Checkbox id={`lb-type-${index}-trackable`} checked={row.trackable} disabled={!canManage}
                          onCheckedChange={(checked) => change(index, { trackable: checked === true })} />
                <Label htmlFor={`lb-type-${index}-trackable`} className="whitespace-nowrap font-normal">Can be marked done</Label>
              </div>
              {canManage && (
                <div className="flex h-10 items-center">
                  <Button variant="ghost" size="sm" disabled={index === 0} onClick={() => move(index, -1)}
                          aria-label={`Move ${row.label || 'this type'} up`}><ArrowUp className="h-4 w-4" /></Button>
                  <Button variant="ghost" size="sm" disabled={index === rows.length - 1} onClick={() => move(index, 1)}
                          aria-label={`Move ${row.label || 'this type'} down`}><ArrowDown className="h-4 w-4" /></Button>
                  <Button variant="ghost" size="sm" className="text-destructive" disabled={rows.length === 1}
                          onClick={() => { setDirty(true); setRows((all) => all.filter((_, i) => i !== index)) }}
                          aria-label={`Remove ${row.label || 'this type'}`}><Trash2 className="h-4 w-4" /></Button>
                </div>
              )}
            </li>
          ))}
        </ul>
        {canManage && (
          <Button variant="outline" onClick={() => {
            setDirty(true)
            setRows((all) => [...all, { value: '', label: '', color: 'slate', trackable: false }])
          }}>
            <Plus className="mr-1.5 h-4 w-4" />Add an entry type
          </Button>
        )}
        <p className="text-xs text-muted-foreground">
          Entries that can be marked done stay at the top of the Logbook until marked.
        </p>

        <div className="space-y-1.5 border-t pt-4">
          <Label htmlFor="lb-max-mb">Largest attachment</Label>
          <div className="flex items-center gap-2">
            <Input id="lb-max-mb" className="w-24" value={maxMb} inputMode="numeric" disabled={!canManage}
                   aria-invalid={mbProblem} aria-describedby="lb-max-mb-limit"
                   onChange={(e) => { setDirty(true); setMaxMb(e.target.value) }} />
            <span id="lb-max-mb-limit" className="text-sm text-muted-foreground">
              MB per file, 1 to {settings.max_attachment_mb_limit}
            </span>
          </div>
        </div>

        {canManage && (
          <div className="flex items-center gap-3">
            <Button onClick={save} disabled={saving || !dirty || mbProblem || nameless}>
              {saving && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}Save
            </Button>
            {nameless && <span className="text-xs text-destructive">Every type needs a name.</span>}
            {mbProblem && <span className="text-xs text-destructive">The size is a whole number in that range.</span>}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
