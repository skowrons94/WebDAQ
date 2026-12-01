/**
 * API tokens (server: app/services/api_tokens.py) — what a script sends
 * instead of a person's password.
 *
 * The types and the small decisions the page makes about a token, kept apart
 * from the component so they can be tested on their own.
 */
import type { Role } from '@/lib/api'
import { formatDate, formatDateTime } from '@/lib/datetime'

export type TokenRole = Exclude<Role, 'admin'>

export interface ApiToken {
  id: number
  name: string
  /** The start of the token (wdq_ and its id): enough to recognise one found in a script. */
  prefix: string
  role: TokenRole
  read_only: boolean
  created_at: string | null
  /** null: it never expires. */
  expires_at: string | null
  last_used_at: string | null
  last_used_address: string | null
  /** active, or why it opens nothing: expired, owner (deactivated or gone), role (the owner has less now). */
  state: 'active' | 'expired' | 'revoked' | 'owner' | 'role'
  /** Only in the administrators' list; null when the account is gone. */
  owner?: string | null
}

export interface TokenLimits {
  /** The roles this account may give a token: never more than its own. */
  roles: TokenRole[]
  default_days: number
  max_days: number
}

/** How long a new token works. 'never' is a choice of its own, never a default. */
export type ExpiryChoice = '30' | '90' | '365' | 'custom' | 'never'

export const EXPIRY_CHOICES: { value: ExpiryChoice; label: string }[] = [
  { value: '30', label: '30 days' },
  { value: '90', label: '90 days' },
  { value: '365', label: '1 year' },
  { value: 'custom', label: 'Another number of days' },
  { value: 'never', label: 'Never' },
]

export interface NewToken {
  name: string
  role: TokenRole
  readOnly: boolean
  expiry: ExpiryChoice
  /** The number typed where expiry is 'custom'. */
  customDays: string
  /** Ticked by hand where expiry is 'never'. */
  neverConfirmed: boolean
}

export const emptyNewToken = (): NewToken =>
  ({ name: '', role: 'viewer', readOnly: false, expiry: '365', customDays: '', neverConfirmed: false })

/** Why this cannot be sent yet, or null when it can. */
export function newTokenProblem(form: NewToken, limits: Pick<TokenLimits, 'max_days'> = { max_days: 3650 }): string | null {
  const name = form.name.trim()
  if (!name) return 'Give it a name: what will use it.'
  if (name.length > 64) return 'The name is at most 64 characters.'
  if (form.expiry === 'custom') {
    const text = form.customDays.trim()
    const days = Number(text)
    if (!/^\d+$/.test(text) || days < 1 || days > limits.max_days) {
      return `A whole number of days, 1 to ${limits.max_days}.`
    }
  }
  if (form.expiry === 'never' && !form.neverConfirmed) {
    return 'Tick the box to confirm a token that never expires.'
  }
  return null
}

/** The request body for POST /me/tokens. Call only when newTokenProblem is null. */
export function newTokenBody(form: NewToken): Record<string, unknown> {
  const body: Record<string, unknown> = {
    name: form.name.trim().replace(/\s+/g, ' '),
    role: form.role,
    read_only: form.readOnly,
  }
  if (form.expiry === 'never') body.never_expires = true
  else body.expires_in_days = Number(form.expiry === 'custom' ? form.customDays.trim() : form.expiry)
  return body
}

/** What a token may do, in the words of the page. */
export function tokenMay(token: Pick<ApiToken, 'role' | 'read_only'>): string {
  if (token.role === 'viewer') return 'Reads'
  return token.read_only ? 'Reads (operator, limited to reading)' : 'Reads and acts (operator)'
}

const DAY_MS = 24 * 3600 * 1000

/** "Expires in 12 days", "Expired on …", "Never expires" — and whether it deserves attention. */
export function expiryText(token: Pick<ApiToken, 'expires_at'>, now: Date = new Date()): { text: string; soon: boolean } {
  if (!token.expires_at) return { text: 'Never expires', soon: false }
  const ends = new Date(token.expires_at)
  if (Number.isNaN(ends.getTime())) return { text: 'Expiry unknown', soon: false }
  const left = ends.getTime() - now.getTime()
  const date = formatDate(ends)
  if (left <= 0) return { text: `Expired on ${date}`, soon: true }
  const days = Math.ceil(left / DAY_MS)
  if (days <= 1) return { text: 'Expires within a day', soon: true }
  if (days <= 30) return { text: `Expires in ${days} days`, soon: days <= 14 }
  return { text: `Expires on ${date}`, soon: false }
}

/** Why a token that is listed opens nothing, or null while it works. */
export function stateText(token: Pick<ApiToken, 'state'>): string | null {
  switch (token.state) {
    case 'active': return null
    case 'expired': return 'Expired: it no longer works'
    case 'revoked': return 'Revoked'
    case 'owner': return 'Its account is deactivated or removed: it does not work'
    case 'role': return 'Its account has a lower role now: it does not work'
    default: return 'It does not work'
  }
}

export function lastUsedText(token: Pick<ApiToken, 'last_used_at' | 'last_used_address'>): string {
  if (!token.last_used_at) return 'Never used'
  const when = new Date(token.last_used_at)
  const at = Number.isNaN(when.getTime()) ? token.last_used_at : formatDateTime(when, { seconds: true })
  return `Last used ${at}${token.last_used_address ? ` from ${token.last_used_address}` : ''}`
}
