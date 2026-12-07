/**
 * The one way a charge is written, in µC from the server: µC below 1000 µC,
 * mC up to 1000 mC, C above. The overview, the beam panel and the Logbook all
 * use it, so the same run never reads "0.85 mC" on one page and "850 µC" on
 * the next.
 */
export function formatCharge(microCoulombs: number | null | undefined): string {
  if (microCoulombs === null || microCoulombs === undefined) return '—'
  const value = Number(microCoulombs)
  if (!Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  if (abs >= 1e6) return `${(value / 1e6).toFixed(3)} C`
  if (abs >= 1e3) return `${(value / 1e3).toFixed(3)} mC`
  return `${value.toFixed(2)} µC`
}

export type ChargeUnit = 'µC' | 'mC' | 'C'
const SCALE: Record<ChargeUnit, number> = { 'µC': 1, mC: 1e3, C: 1e6 }

/** One unit for a column of charges, by the largest: the rule of
 *  formatCharge, applied once so a column does not mix mC and µC. */
export function chargeUnitFor(values: Array<number | null | undefined>): ChargeUnit {
  const max = Math.max(0, ...values.map((v) => Math.abs(Number(v))).filter(Number.isFinite))
  return max >= 1e6 ? 'C' : max >= 1e3 ? 'mC' : 'µC'
}

/** A charge in µC, written in `unit`. */
export function formatChargeIn(microCoulombs: number | null | undefined, unit: ChargeUnit): string {
  if (microCoulombs === null || microCoulombs === undefined) return '—'
  const value = Number(microCoulombs)
  if (!Number.isFinite(value)) return '—'
  return `${(value / SCALE[unit]).toFixed(unit === 'µC' ? 2 : 3)} ${unit}`
}
