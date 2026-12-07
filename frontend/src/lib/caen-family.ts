/**
 * Which CAEN digitizer family a board belongs to, and which register manual
 * describes its DPP firmware. The same rules as server/app/utils/caen_families.py:
 *
 *   x725  250 MS/s 14 bit  PHA UM5678 rev5, PSD UM4380 rev7
 *   x730  500 MS/s 14 bit  the same
 *   x724  100 MS/s 14 bit  PHA UM6769 rev4 (AMC 128.64+), UM5407 rev3 legacy (128.x, x < 64)
 *   x781  100 MS/s 14 bit  as the x724
 *   x782  100 MS/s 14 bit  PHA UM6769 rev4
 *   x720  250 MS/s 12 bit  PSD UM4855 rev1 (also the DT5790)
 */

export type CaenFamily = 'x725' | 'x730' | 'x724' | 'x781' | 'x782' | 'x720' | 'x751' | 'x740' | 'x743'

const FAMILIES: CaenFamily[] = ['x725', 'x730', 'x724', 'x781', 'x782', 'x720', 'x751', 'x740', 'x743']
const ALIASES: Record<string, CaenFamily> = { '5790': 'x720' }

/** 'V1725S', 'DT5730SB', 'VX1724', 'N6725' -> 'x725', ...; null when unknown. */
export function caenFamilyOf(modelName: string | null | undefined): CaenFamily | null {
  const four = /(\d{4})/.exec(String(modelName ?? ''))?.[1]
  if (!four) return null
  if (ALIASES[four]) return ALIASES[four]
  const candidate = `x${four.slice(1)}` as CaenFamily
  return FAMILIES.includes(candidate) ? candidate : null
}

/** The number after the dot of an AMC firmware release ('128.78' -> 78). */
export function amcMinor(amc: string | null | undefined): number | null {
  const m = /^\s*\d+\.(\d+)/.exec(String(amc ?? ''))
  return m ? Number(m[1]) : null
}

/** An x724/x781 on the legacy DPP-PHA firmware (AMC 128.x, x < 64). Unknown counts as current. */
export function isLegacyPha(modelName: string | null | undefined, amc: string | null | undefined): boolean {
  const fam = caenFamilyOf(modelName)
  if (fam !== 'x724' && fam !== 'x781') return false
  const minor = amcMinor(amc)
  return minor !== null && String(amc).trim().startsWith('128.') && minor < 64
}

/** The x724/x781/x782 DPP-PHA register set (UM6769/UM5407), not the x725/x730 one. */
export const isSlowPha = (fam: CaenFamily | null) => fam === 'x724' || fam === 'x781' || fam === 'x782'

/** What decides a board's register set: its family, firmware and DPP. */
export interface RegisterContext {
  family: CaenFamily | null
  dpp: 'DPP-PHA' | 'DPP-PSD' | string | null
  legacy: boolean
}

export function registerContext(modelName: string | null | undefined, dpp: string | null | undefined,
                                amc?: string | null): RegisterContext {
  return { family: caenFamilyOf(modelName), dpp: dpp ?? null, legacy: isLegacyPha(modelName, amc) }
}
