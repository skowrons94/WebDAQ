import type { CoincConfig } from '@/lib/api'

/**
 * What a saved run keeps, as the run panel's "Save" offers it: nothing, the
 * raw data ("binary"), the raw data and the coincidence file, or the
 * coincidence file only. Made of three settings: saving on or off, and the
 * coincidence settings' raw_data and coincidence_file. The coincidence file
 * needs a gate that is on and writes to it; without one, the server writes
 * the raw data whatever was chosen, and so does this.
 */
export type SaveMode = 'none' | 'raw' | 'both' | 'coinc'

export function hasWritingGate(cfg: CoincConfig | null | undefined): boolean {
  return !!cfg && cfg.gates.some((g) => g.enabled && g.write && g.channels.length > 0)
}

export function saveMode(saving: boolean, cfg: CoincConfig | null | undefined): SaveMode {
  if (!saving) return 'none'
  if (!cfg || !cfg.coincidence_file || !hasWritingGate(cfg)) return 'raw'
  return cfg.raw_data ? 'both' : 'coinc'
}

/** The choices as the run panel and the Coincidences page name them. The
 *  binary is the raw data file (.caendat, SIS3316 .h5); the coincidences are
 *  the coincidence file (.wdqc). */
export const SAVE_MODE_LABELS: Record<SaveMode, string> = {
  none: 'off',
  raw: 'binary',
  both: 'binary and coincidences',
  coinc: 'coincidences',
}
