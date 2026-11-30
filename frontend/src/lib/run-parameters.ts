// Pure helpers for the experiment's run parameters (no React, no requests):
// see components/run-parameters.tsx and server/app/services/run_fields.py.
import type { RunField, RunParameter, RunParameters, RunType } from '@/lib/api'

/** "Gas pressure (mbar)". */
export const fieldLabel = (field: { label: string; unit?: string }): string =>
  field.unit ? `${field.label} (${field.unit})` : field.label

/** A recorded value as a person reads it: with the unit it was recorded in. */
export const parameterText = (entry: RunParameter | undefined): string | undefined =>
  entry == null || entry.value == null || entry.value === ''
    ? undefined
    : entry.unit ? `${entry.value} ${entry.unit}` : String(entry.value)

/** What a run recorded, as the text its inputs start with. */
export function parameterInputs(fields: RunField[], recorded: RunParameters | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  for (const field of fields) {
    const value = recorded?.[field.key]?.value
    out[field.key] = value == null ? '' : String(value)
  }
  return out
}

/** Why these entries cannot be saved, or null: a number field holds something that is not one. */
export function parameterProblem(fields: RunField[], values: Record<string, string>): string | null {
  for (const field of fields) {
    const text = (values[field.key] ?? '').trim()
    if (field.type === 'number' && text && !Number.isFinite(Number(text.replace(',', '.')))) {
      return `${field.label} is a number.`
    }
  }
  return null
}

/** As sent to the server: a decimal comma is accepted where a number is expected. */
export function parameterPayload(fields: RunField[], values: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {}
  for (const field of fields) {
    const text = (values[field.key] ?? '').trim()
    out[field.key] = field.type === 'number' ? text.replace(',', '.') : text
  }
  return out
}

/** "Gas pressure" → "gas_pressure": what the server accepts as a key. */
export function keyFromLabel(label: string): string {
  const key = label.normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase()
    .replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').replace(/^([0-9])/, 'p_$1')
  return key.slice(0, 40)
}


/**
 * A run's type as a person reads it: the experiment's label for it, or — for a
 * type a run recorded before the list changed — the value itself, tidied.
 */
export function runTypeLabel(types: RunType[], value: string | null | undefined): string {
  if (!value) return ''
  const known = types.find((t) => t.value === value)
  if (known) return known.label
  return value.replace(/[-_]/g, ' ').replace(/^\w/, (letter) => letter.toUpperCase())
}

/** The types to offer for a run: the experiment's, and the run's own if it is not one of them. */
export function runTypeChoices(types: RunType[], current: string | null | undefined): RunType[] {
  if (!current || types.some((t) => t.value === current)) return types
  return [...types, { value: current, label: runTypeLabel(types, current), beam: true }]
}

/** "Long run" → "long-run": what the server accepts as a run type value. */
export function typeValueFromLabel(label: string): string {
  return label.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32)
}
