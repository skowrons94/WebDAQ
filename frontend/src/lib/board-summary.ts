/**
 * One board's numbers for its Overview card, from /experiment/stats: the total
 * rate, how many channels count, the busiest one, the pile-up, lost and
 * saturated fractions, and the rate the board writes to disk.
 */

export type StatsChannel = {
  channel: number
  event_rate?: number
  pileup_rate?: number
  lost_rate?: number
  satu_rate?: number
}

export type StatsBoard = {
  board_id?: number | string
  webdaq_id?: string
  write_rate?: number
  channels?: StatsChannel[]
}

export type BoardSummary = {
  rate: number
  /** Channels with a nonzero rate. */
  counting: number
  busiest: { channel: number; rate: number } | null
  /** Fractions of the events, 0–1; null without events. */
  pileup: number | null
  lost: number | null
  saturated: number | null
  /** Bytes per second written to disk. */
  writeBps: number
}

const n = (v: unknown) => (Number.isFinite(Number(v)) ? Number(v) : 0)

export function boardKey(b: StatsBoard): string {
  return String(b.webdaq_id ?? b.board_id)
}

export function summarizeBoard(b: StatsBoard): BoardSummary {
  const chans = b.channels ?? []
  let rate = 0, pileup = 0, lost = 0, sat = 0, counting = 0
  let busiest: BoardSummary['busiest'] = null
  for (const c of chans) {
    const r = n(c.event_rate)
    rate += r
    pileup += n(c.pileup_rate)
    lost += n(c.lost_rate)
    sat += n(c.satu_rate)
    if (r > 0) counting += 1
    if (r > 0 && (!busiest || r > busiest.rate)) busiest = { channel: n(c.channel), rate: r }
  }
  // Lost events never reached the rate: they count against the events the board saw.
  const frac = (x: number, of: number) => (of > 0 ? x / of : null)
  return {
    rate,
    counting,
    busiest,
    pileup: frac(pileup, rate),
    lost: frac(lost, rate + lost),
    saturated: frac(sat, rate),
    writeBps: n(b.write_rate),
  }
}

/** "4.8 %", "0.03 %", "0 %"; "—" for no value. */
export function formatPercent(f: number | null): string {
  if (f === null || !Number.isFinite(f)) return '—'
  const p = f * 100
  if (p === 0) return '0 %'
  if (p < 0.1) return `${p.toFixed(2)} %`
  if (p < 10) return `${p.toFixed(1)} %`
  return `${p.toFixed(0)} %`
}

/** Disk write rate: "0 B/s", "820 kB/s", "12.4 MB/s". */
export function formatWriteRate(bps: number): string {
  if (!Number.isFinite(bps) || bps <= 0) return '0 B/s'
  if (bps < 1024) return `${bps.toFixed(0)} B/s`
  if (bps < 1024 ** 2) return `${(bps / 1024).toFixed(0)} kB/s`
  return `${(bps / 1024 ** 2).toFixed(bps < 10 * 1024 ** 2 ? 1 : 0)} MB/s`
}
