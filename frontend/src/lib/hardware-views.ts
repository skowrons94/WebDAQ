/**
 * Small decisions of the hardware views (Monitored trends, Waveforms, PSD,
 * Tuner, Boards), kept here so they can be tested without a browser.
 */

// ── Monitored trends ─────────────────────────────────────────────────────────

export type MetricReading = { value: number | null; timestamp: string | null } | undefined

/**
 * Where the monitored metrics stand as a whole:
 *  - 'none': nothing configured yet (the page offers "Add metric");
 *  - 'off': metrics configured, but every one is switched off;
 *  - 'awaiting': configured and on, but none has sent a sample yet (a run's
 *    rates, say, before the first run) — not the same as "nothing configured";
 *  - 'reading': at least one has a value.
 */
export function metricsState(
  paths: { path: string; enabled: boolean }[],
  readings: Record<string, MetricReading>,
): 'none' | 'off' | 'awaiting' | 'reading' {
  if (paths.length === 0) return 'none'
  const on = paths.filter((p) => p.enabled)
  if (on.length === 0) return 'off'
  return on.some((p) => hasSample(readings[p.path])) ? 'reading' : 'awaiting'
}

/** A reading with a number in it. */
export function hasSample(reading: MetricReading): boolean {
  return !!reading && reading.value !== null && reading.value !== undefined && Number.isFinite(Number(reading.value))
}

/** The line under one metric's value. */
export function metricSampleLine(enabled: boolean, reading: MetricReading, formatTime: (t: string) => string): string {
  if (!enabled) return 'Switched off'
  if (!reading) return 'No sample yet'
  if (!hasSample(reading)) return 'No recent sample'
  return reading.timestamp ? `Sample at ${formatTime(reading.timestamp)}` : 'Sample time not reported'
}

// ── Waveforms ────────────────────────────────────────────────────────────────

/** "Frozen 12 s ago", "Frozen 3 min ago": how old the traces on screen are. */
export function frozenAge(frozenAtMs: number, nowMs: number): string {
  const s = Math.max(0, Math.round((nowMs - frozenAtMs) / 1000))
  if (s < 60) return `${s} s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m} min`
  const h = Math.floor(m / 60)
  return `${h} h ${m % 60} min`
}

// ── PSD ──────────────────────────────────────────────────────────────────────

/**
 * Why a board has no PSD plot, when that can be told from what the server
 * says about it: its firmware (a CAEN board on DPP-PHA, which a board is
 * added with), or the board itself (a model or driver that records no pulse
 * shape). null for a board that does record it.
 */
export function psdLimitation(board: {
  vendor?: string | null
  dpp?: string | null
  driver?: string | null
  simulated?: boolean | null
  capabilities?: { psd?: boolean } | null
}, offers: boolean): { kind: 'firmware' | 'board'; text: string } | null {
  if (offers) return null
  const dpp = String(board.dpp ?? '').toUpperCase()
  const caen = (board.driver ?? (board.vendor === 'sis3316' ? 'sis3316' : 'caen')) === 'caen' && !board.simulated
  if (caen && dpp.startsWith('DPP-') && dpp !== 'DPP-PSD') {
    return { kind: 'firmware', text: `${dpp} firmware records energies, not pulse shape. PSD needs DPP-PSD firmware, chosen when the board is added.` }
  }
  if (board.simulated) return { kind: 'board', text: 'The simulated board records energies, not pulse shape.' }
  return { kind: 'board', text: 'This board records no pulse shape.' }
}

// ── Board settings ───────────────────────────────────────────────────────────

/**
 * The save state of a board's settings form, in one line: how many values
 * are unsaved and where, and when a save takes effect.
 */
export function settingsSaveState(
  change: { board?: Record<string, unknown>; channels?: Record<string, Record<string, unknown>> } | null,
  when: { running: boolean; online: boolean },
): string {
  if (!change) return 'No unsaved changes.'
  const board = Object.keys(change.board ?? {}).length
  const channels = Object.keys(change.channels ?? {})
  const values = board + channels.reduce((n, c) => n + Object.keys(change.channels![c]).length, 0)
  const where = [
    board ? 'board-wide' : null,
    channels.length ? `${channels.length === 1 ? 'channel' : 'channels'} ${channels.join(', ')}` : null,
  ].filter(Boolean).join(' and ')
  const applies = when.running ? (when.online ? 'applies at once' : 'applies at the next run') : 'applies at the next run'
  return `${values} unsaved ${values === 1 ? 'value' : 'values'} (${where}); saving ${applies}.`
}

/**
 * A driver's "read with" note, split into what a physicist uses ("numpy
 * (three lines, in the documentation)") and the code references (dotted
 * Python module paths), which belong with the record layout.
 */
export function splitReader(reader: string): { plain: string; code: string[] } {
  const parts = reader.split(';').map((p) => p.trim()).filter(Boolean)
  const isPath = (p: string) => /^[A-Za-z_]\w*(\.[A-Za-z_]\w*){2,}(\(\))?$/.test(p)
  return { plain: parts.filter((p) => !isPath(p)).join('; '), code: parts.filter(isPath) }
}
