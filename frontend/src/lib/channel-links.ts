/**
 * Links that carry a board and channel from one view to another: from a
 * board or an ROI on the overview to its rates, health or spectrum, with the
 * same channel selected on arrival. The address keeps it (a link can be
 * bookmarked or sent); the Dashboard puts it in its store (dashboard-tab-store
 * `selection`) for the view to read.
 */

export interface ChannelSelection {
  board: string
  /** Absent: the whole board. */
  channel?: number
  /** One card of the Histograms page (a coincidence gate's spectrum). */
  histogram?: string
}

export type ChannelView = 'runstats' | 'health' | 'histograms' | 'waveforms'

/** /dashboard?tab=histograms&board=0&channel=1 */
export function channelHref(view: ChannelView, selection: ChannelSelection): string {
  const params = new URLSearchParams({ tab: view, board: String(selection.board) })
  if (selection.channel !== undefined && Number.isInteger(selection.channel) && selection.channel >= 0) {
    params.set('channel', String(selection.channel))
  }
  if (selection.histogram) params.set('histogram', selection.histogram)
  return `/dashboard?${params.toString()}`
}

/** The selection a query string asks for, or null (no board, or nonsense). */
export function readChannelSelection(search: string): ChannelSelection | null {
  const params = new URLSearchParams(search)
  const board = params.get('board')
  if (!board || !/^[\w.-]{1,64}$/.test(board)) return null
  const raw = params.get('channel')
  const channel = raw !== null && /^\d{1,4}$/.test(raw) ? Number(raw) : undefined
  const histogram = params.get('histogram')
  return {
    board,
    ...(channel === undefined ? {} : { channel }),
    ...(histogram && /^[\w.-]{1,120}$/.test(histogram) ? { histogram } : {}),
  }
}
