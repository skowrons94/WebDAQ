/**
 * The metrics an experiment pins to the top of the Stats page.
 *
 * A pin refers to one of the monitored metrics; its label and unit are that
 * metric's (the server fills them in), and `decimals` is how many digits the
 * big number shows — null when the size of the value should decide.
 * Kept free of React so the rules can be tested on their own.
 */

export type PinnedMetric = {
  path: string
  label: string
  unit: string
  decimals: number | null
  /** false when the metric is switched off on the Stats page: it is not read. */
  enabled: boolean
}

/** What the server stores for one pin. */
export type PinRequest = { path: string; decimals: number | null }

// The same limits the server enforces (services/pinned_metrics.py), so the
// page can say no before a round trip.
export const MAX_PINNED = 12
export const MAX_DECIMALS = 9

/** A reading is easier to compare across metrics when its magnitude decides the format. */
export function formatReadingAuto(value: number): string {
  if (value === 0) return '0'
  const magnitude = Math.abs(value)
  if (magnitude >= 1e6 || magnitude < 1e-3) return value.toExponential(3)
  if (magnitude >= 100) return value.toFixed(1)
  return value.toFixed(3)
}

/** The big number of a pinned card; an em dash where there is no reading. */
export function formatPinnedValue(value: number | null | undefined, decimals: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  if (decimals === null) return formatReadingAuto(value)
  const digits = Math.min(MAX_DECIMALS, Math.max(0, Math.trunc(decimals)))
  // A fixed number of decimals cannot show 3e-7 or 4e9 in a card's width;
  // there the exponent is the honest reading.
  const magnitude = Math.abs(value)
  if (value !== 0 && (magnitude >= 1e9 || magnitude < 0.5 * 10 ** -digits)) {
    return value.toExponential(Math.max(digits, 1))
  }
  return value.toFixed(digits)
}

export function isPinned(pinned: { path: string }[], path: string): boolean {
  return pinned.some(pin => pin.path === path)
}

/** What to send to the server for this list of cards. */
export function pinRequests(pinned: { path: string; decimals: number | null }[]): PinRequest[] {
  return pinned.map(({ path, decimals }) => ({ path, decimals }))
}

/**
 * Pin the metric at the end of the row, or take it off. Returns the new list,
 * or a sentence saying why not.
 */
export function togglePin(pinned: PinRequest[], path: string): PinRequest[] | string {
  if (isPinned(pinned, path)) return pinned.filter(pin => pin.path !== path)
  if (pinned.length >= MAX_PINNED) {
    return `At most ${MAX_PINNED} metrics can be pinned. Unpin one first.`
  }
  return [...pinned, { path, decimals: null }]
}

/** The same list with one card's decimals changed ('' or 'auto': let the value decide). */
export function withDecimals(pinned: PinRequest[], path: string, choice: string): PinRequest[] {
  const parsed = /^\d+$/.test(choice) ? Math.min(MAX_DECIMALS, Number(choice)) : null
  return pinned.map(pin => (pin.path === path ? { ...pin, decimals: parsed } : pin))
}
