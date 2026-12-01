'use client'

// Settings drawn from a schema: the fields a current module or a digitizer
// driver declares (server/app/hardware/current/base.py SettingField), so a
// laboratory's own instrument needs no page written for it. Used by the
// current-module card, "add a board" and the settings of a generic board.
import { Label } from '@/components/ui/label'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type { CurrentModuleField } from '@/lib/api'
import { moduleFieldLabel } from '@/lib/current-modules'

type Values = Record<string, string | boolean>

/** The control alone, named for a screen reader: for a table cell under a column heading. */
export function SchemaControl({ field, id, value, onChange, disabled, label }: {
  field: CurrentModuleField
  id: string
  value: string | boolean | undefined
  onChange: (value: string | boolean) => void
  disabled?: boolean
  /** The accessible name where no <Label> points at the control. */
  label?: string
}) {
  if (field.type === 'boolean') {
    return <Switch id={id} aria-label={label} checked={value === true} onCheckedChange={onChange} disabled={disabled} />
  }
  if (field.type === 'choice') {
    return (
      <Select value={String(value ?? '')} onValueChange={onChange} disabled={disabled}>
        <SelectTrigger id={id} aria-label={label}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {(field.choices ?? []).map((choice) => (
            <SelectItem key={choice} value={choice}>{choice}</SelectItem>
          ))}
        </SelectContent>
      </Select>
    )
  }
  return (
    <Input
      id={id}
      aria-label={label}
      inputMode={field.type === 'number' ? 'decimal' : undefined}
      value={String(value ?? '')}
      onChange={(e) => onChange(e.target.value)}
      disabled={disabled}
    />
  )
}

/** One field: its label (with the unit), the control, and the help line. */
export function SchemaField({ field, id, value, onChange, disabled }: {
  field: CurrentModuleField
  id: string
  value: string | boolean | undefined
  onChange: (value: string | boolean) => void
  disabled?: boolean
}) {
  return (
    <div className="space-y-2">
      {field.type === 'boolean' ? (
        <div className="flex items-center gap-3">
          <SchemaControl field={field} id={id} value={value} onChange={onChange} disabled={disabled} />
          <Label htmlFor={id}>{moduleFieldLabel(field)}</Label>
        </div>
      ) : (
        <>
          <Label htmlFor={id}>{moduleFieldLabel(field)}</Label>
          <SchemaControl field={field} id={id} value={value} onChange={onChange} disabled={disabled} />
        </>
      )}
      {field.help && <p className="text-xs text-muted-foreground">{field.help}</p>}
    </div>
  )
}

/** Every field of a schema, one after the other; the parent decides the spacing or the grid. */
export function SchemaFields({ schema, values, onChange, idPrefix, disabled }: {
  schema: CurrentModuleField[]
  values: Values
  onChange: (key: string, value: string | boolean) => void
  /** Makes the ids unique on the page: "plugin-<module>". */
  idPrefix: string
  disabled?: boolean
}) {
  return (
    <>
      {schema.map((field) => (
        <SchemaField
          key={field.key}
          field={field}
          id={`${idPrefix}-${field.key}`}
          value={values[field.key]}
          onChange={(value) => onChange(field.key, value)}
          disabled={disabled}
        />
      ))}
    </>
  )
}
