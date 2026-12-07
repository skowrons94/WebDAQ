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
// A number as the server reads it: digits with a decimal point or comma and
// an exponent ("0x10" or "1_000" are not numbers here).
const NUMBER = /^[-+]?(\d+([.,]\d*)?|[.,]\d+)([eE][-+]?\d+)?$/

/** What is wrong with one parameter's text, or null. */
export function fieldProblem(field: RunField, text: string | undefined): string | null {
  const value = (text ?? '').trim()
  if (field.type === 'number' && value && (!NUMBER.test(value) || !Number.isFinite(Number(value.replace(',', '.'))))) {
    return `${field.label} is a number.`
  }
  return null
}

export function parameterProblem(fields: RunField[], values: Record<string, string>): string | null {
  for (const field of fields) {
    const problem = fieldProblem(field, values[field.key])
    if (problem) return problem
  }
  return null
}

/** What the server did not save, said per parameter: "Beam current: a number is needed". */
export function refusedText(fields: RunField[], refused: Record<string, string> | undefined | null): string | null {
  if (!refused || !Object.keys(refused).length) return null
  const labels = Object.fromEntries(fields.map((f) => [f.key, f.label]))
  return Object.entries(refused).map(([key, why]) => {
    const label = labels[key] ?? key
    return `${label} not saved (${shortReason(label, why)})`
  }).join('; ')
}

/** A refusal said after its field's name: "Beam energy is a number." -> "must be a number". */
export function shortReason(label: string, why: string): string {
  let text = String(why ?? '').trim().replace(/\.+$/, '')
  if (label && text.startsWith(`${label} `)) text = text.slice(label.length + 1)
  if (text.startsWith('is ')) text = `must be ${text.slice(3)}`
  return text
}

/** A parameter in the running run's one-line description: "Beam current
 *  10.5 µA". A number field shows the number read, or nothing when it does not
 *  read as one (with Save off it was never checked: "10 uA µA"). */
export function parameterLine(field: RunField, text: string | undefined): string {
  const value = (text ?? '').trim()
  if (!value || fieldProblem(field, value)) return ''
  // As typed (2.0 stays 2.0), with a decimal comma read as a point.
  const shown = field.type === 'number' ? value.replace(',', '.') : value
  return `${field.label} ${shown}${field.unit ? ` ${field.unit}` : ''}`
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
