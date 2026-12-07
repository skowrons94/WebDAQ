'use client'

import { useQuery } from '@tanstack/react-query'

import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { getRunFields, type RunField, type RunType } from '@/lib/api'
import { fieldLabel, fieldProblem } from '@/lib/run-parameters'

export {
  fieldLabel, fieldProblem, parameterInputs, parameterPayload, parameterProblem, parameterText, refusedText, runTypeLabel,
} from '@/lib/run-parameters'

/** The run parameters this experiment records (Settings → Run parameters). */
export function useRunFields(): RunField[] {
  const { data } = useQuery({ queryKey: ['run-fields'], queryFn: getRunFields, staleTime: 30_000 })
  return data?.fields ?? EMPTY
}
const EMPTY: RunField[] = []

/** The kinds of run this experiment tells apart (same request as the parameters). */
export function useRunTypes(): RunType[] {
  const { data } = useQuery({ queryKey: ['run-fields'], queryFn: getRunFields, staleTime: 30_000 })
  return data?.run_types ?? NO_TYPES
}
const NO_TYPES: RunType[] = []

/** One input per run parameter of the experiment, by its type. */
export function RunParameterInputs({ fields, values, onChange, disabled = false, idPrefix }: {
  fields: RunField[]
  values: Record<string, string>
  onChange: (key: string, value: string) => void
  disabled?: boolean
  idPrefix: string
}) {
  return (
    <>
      {fields.map((field) => {
        const id = `${idPrefix}-${field.key}`
        const value = values[field.key] ?? ''
        return (
          <div key={field.key} className="flex flex-col gap-2">
            <Label htmlFor={id} title={field.description}>{fieldLabel(field)}</Label>
            {field.type === 'choice' ? (
              <Select value={value || undefined} onValueChange={(v) => onChange(field.key, v === NONE ? '' : v)} disabled={disabled}>
                <SelectTrigger id={id}><SelectValue placeholder="Select" /></SelectTrigger>
                <SelectContent position="popper">
                  <SelectItem value={NONE}>—</SelectItem>
                  {(field.choices ?? []).map((choice) => (
                    <SelectItem key={choice} value={choice}>{choice}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : (
              <Input
                id={id}
                type="text"
                inputMode={field.type === 'number' ? 'decimal' : undefined}
                value={value}
                onChange={(e) => onChange(field.key, e.target.value)}
                disabled={disabled}
                aria-invalid={fieldProblem(field, value) ? true : undefined}
                className={fieldProblem(field, value) ? 'border-destructive focus-visible:ring-destructive' : undefined}
              />
            )}
          </div>
        )
      })}
    </>
  )
}
// Radix Select has no empty value: this stands for "not given".
const NONE = '__none__'
