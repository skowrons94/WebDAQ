import type { CoincConfig } from '@/lib/api'

/**
 * What a saved run keeps, as the run panel's "Save" offers it: nothing, the
 * raw data ("every hit"), the raw data and the coincidence file, or the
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

/** The same in words, after "Saved runs keep". */
export const SAVE_MODE_WORDS: Record<SaveMode, string> = {
  none: 'nothing: saving is off',
  raw: 'every hit',
  both: 'every hit and the coincidence file',
  coinc: 'the coincidence file only',
}
