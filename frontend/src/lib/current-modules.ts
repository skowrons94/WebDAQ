// Pure helpers for the current modules a page did not know beforehand (no
// React, no requests): see components/current-plugin-settings.tsx and
// server/app/hardware/current/base.py, which checks the same things again.
import type { CurrentModuleField, CurrentModuleInfo, CurrentModuleValues } from '@/lib/api'

/** The four modules every installation has, for when the server's list cannot be read. */
export const BUILTIN_MODULES: CurrentModuleInfo[] = [
  ['none', 'no current module', 'None: this experiment measures no beam current', true],
  ['tetramm', 'TetrAMM', 'TetrAMM (4-channel TCP/IP)', false],
  ['rbd9103', 'RBD 9103', 'RBD 9103 (single-channel serial)', true],
  ['graphite', 'Monitored value', 'Monitored value (Graphite metric)', true],
].map(([key, label, description, single]) => ({
  key: key as string, label: label as string, description: description as string,
  single_channel: single as boolean, builtin: true, generic_settings: false, schema: [],
  source: 'built in', available: true, error: null,
}))

/** "Bias (V)". */
export const moduleFieldLabel = (field: CurrentModuleField): string =>
  field.unit ? `${field.label} (${field.unit})` : field.label

/** What a module is called on the page; its key when the list does not have it. */
export const moduleLabel = (modules: CurrentModuleInfo[], key: string): string =>
  modules.find((m) => m.key === key)?.label ?? key

/** The settings as the form starts with them: text for inputs, booleans for switches. */
export function moduleFormValues(
  schema: CurrentModuleField[], settings: CurrentModuleValues | undefined,
): Record<string, string | boolean> {
  const out: Record<string, string | boolean> = {}
  for (const field of schema) {
    const value = settings?.[field.key] ?? field.default
    out[field.key] = field.type === 'boolean' ? value === true : value == null ? '' : String(value)
  }
  return out
}

/** Why the form cannot be saved, or null. The server has the last word; this is the quick one. */
export function moduleFormProblem(
  schema: CurrentModuleField[], values: Record<string, string | boolean>,
): string | null {
  for (const field of schema) {
    if (field.type !== 'number') continue
    const text = String(values[field.key] ?? '').trim().replace(',', '.')
    const number = Number(text)
    if (!text || !Number.isFinite(number)) return `${field.label} must be a number.`
    const unit = field.unit ? ` ${field.unit}` : ''
    if (field.minimum != null && number < field.minimum) return `${field.label} cannot be below ${field.minimum}${unit}.`
    if (field.maximum != null && number > field.maximum) return `${field.label} cannot be above ${field.maximum}${unit}.`
  }
  return null
}

/** As sent to the server: numbers as numbers (a decimal comma is accepted), switches as booleans. */
export function moduleFormPayload(
  schema: CurrentModuleField[], values: Record<string, string | boolean>,
): CurrentModuleValues {
  const out: CurrentModuleValues = {}
  for (const field of schema) {
    const value = values[field.key]
    if (field.type === 'boolean') out[field.key] = value === true
    else if (field.type === 'number') out[field.key] = Number(String(value ?? '').trim().replace(',', '.'))
    else out[field.key] = String(value ?? '').trim()
  }
  return out
}
