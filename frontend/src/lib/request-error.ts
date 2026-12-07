/**
 * What to tell the person when a request failed. "Not reachable" only when
 * there was no answer at all; otherwise the server's own words (`message`,
 * then `error`), else the fallback with the HTTP status.
 */
export function requestError(error: unknown, fallback = 'The server refused it.'): string {
  const e = error as { response?: { status?: number; data?: unknown } } | null | undefined
  if (!e?.response) return 'DAQ server not reachable.'
  const data = e.response.data as { message?: unknown; error?: unknown } | null | undefined
  for (const said of [data?.message, data?.error]) {
    if (typeof said === 'string' && said.trim()) return said
  }
  return e.response.status ? `${fallback} (HTTP ${e.response.status})` : fallback
}

/** A whole number from a form field, or null when it is not one (never NaN). */
export function wholeNumber(text: string | number | null | undefined): number | null {
  const s = String(text ?? '').trim()
  if (!/^-?\d+$/.test(s)) return null
  const n = Number(s)
  return Number.isSafeInteger(n) ? n : null
}

/** A finite number from a form field, or null. */
export function finiteNumber(text: string | number | null | undefined): number | null {
  const s = String(text ?? '').trim()
  if (s === '') return null
  const n = Number(s)
  return Number.isFinite(n) ? n : null
}

/**
 * Whether a refusal means the session is gone. flask-jwt-extended answers 401
 * for a missing or expired token and 422 for a malformed one; only its own
 * answers carry `msg` (server/app/__init__.py _no_session). Any other 422 is a
 * route refusing the request (a calibration fit on too few counts): the person
 * stays logged in.
 */
export function sessionGone(status: number | undefined, data: unknown): boolean {
  if (status === 401) return true
  if (status !== 422) return false
  return typeof (data as { msg?: unknown } | null | undefined)?.msg === 'string'
}
