/**
 * Which events a histogram view counts: with or without pile-up, with or
 * without saturated events. Stored with the view on the server
 * (includePileup / includeSaturated); the server keeps the spectra apart by
 * event class, so a change applies to the whole run so far.
 *
 * A board whose spectra are not kept apart (the SIS3316, an older CAEN
 * module) always gives every event: for its views nothing is offered and
 * nothing is marked, whatever the stored choice says.
 */

export interface EventChoice {
  includePileup: boolean
  includeSaturated: boolean
}

export type EventKey = keyof EventChoice

/** The spectrum request's query: empty when every event is counted. */
export function spectrumQuery(view: EventChoice, splits: boolean): Record<string, number> {
  const query: Record<string, number> = {}
  if (!splits) return query
  if (view.includePileup === false) query.pileup = 0
  if (view.includeSaturated === false) query.saturated = 0
  return query
}

/** What the plot header says is left out ("no pile-up, no saturated"), or "". */
export function leftOutMark(view: EventChoice, splits: boolean): string {
  if (!splits) return ""
  const marks: string[] = []
  if (view.includePileup === false) marks.push("no pile-up")
  if (view.includeSaturated === false) marks.push("no saturated")
  return marks.join(", ")
}

/**
 * The "All plots" switch for one kind of event: ticked only when every view
 * it applies to counts it, so ticking it again puts it back everywhere.
 */
export function allViewsInclude(views: EventChoice[], key: EventKey): boolean {
  return views.every((v) => v[key] !== false)
}
