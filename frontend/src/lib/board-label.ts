/**
 * One way to name a board and its channels on every page: "V1725S 0" and
 * "V1725S 0 · ch 3" — the model as the server reports it, then the board's
 * number. Pages used to say "V1725S #0", "Board 1 - Channel 14",
 * "V1725S (ID: 0)" or "Board 0 / DPP-PHA" for the same thing.
 */

type BoardLike = { id?: string | number | null; name?: string | null; model_name?: string | null }

/** "V1725S 0"; "Board 0" when the model is not known. */
export function boardLabel(board: BoardLike | null | undefined, fallbackId?: string | number): string {
  const id = board?.id ?? fallbackId ?? '?'
  const model = (board?.name || board?.model_name || '').trim()
  return model ? `${model} ${id}` : `Board ${id}`
}

/** "V1725S 0 · ch 3" (channels counted from 0, as on the boards). */
export function channelLabel(board: BoardLike | null | undefined, channel: string | number, fallbackId?: string | number): string {
  return `${boardLabel(board, fallbackId)} · ch ${channel}`
}

/**
 * A stored channel name in the old form ("Board 0 - Channel 3", optionally
 * followed by " / ROI name") as the rest of the site names it; anything else
 * is returned as it is. `boards` gives the model of each board id.
 */
export function tidyChannelName(name: string, boards: BoardLike[] = []): string {
  const m = /^Board (\S+) - Channel (\d+)(.*)$/.exec(name)
  if (!m) return name
  const board = boards.find((b) => String(b.id) === m[1])
  return `${channelLabel(board, m[2], m[1])}${m[3]}`
}
