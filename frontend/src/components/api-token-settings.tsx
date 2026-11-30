'use client'

import { useCallback, useEffect, useState } from 'react'
import { Check, Copy, KeyRound, Loader2, Plus, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import {
  createMyToken, listAllTokens, listMyTokens, revokeAnyToken, revokeMyToken,
} from '@/lib/api'
import {
  EXPIRY_CHOICES, emptyNewToken, expiryText, lastUsedText, newTokenBody, newTokenProblem, stateText,
  tokenMay, type ApiToken, type ExpiryChoice, type NewToken, type TokenLimits, type TokenRole,
} from '@/lib/api-tokens'

const said = (error: unknown, fallback: string): string =>
  (error as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

const ROLE_LABEL: Record<TokenRole, string> = { viewer: 'Viewer', operator: 'Operator' }
const ROLE_MEANS: Record<TokenRole, string> = {
  viewer: 'Reads everything, changes nothing',
  operator: 'Also acts: starts and stops runs, writes notes, changes settings',
}

/** One token in a list: what it is, when it ends, when it was last used, and the button that ends it. */
function TokenRow({ token, busy, onRevoke }: { token: ApiToken; busy: boolean; onRevoke: () => void }) {
  const expiry = expiryText(token)
  const broken = stateText(token)
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-56">
        <p className="truncate text-sm font-medium">
          {token.name}
          {token.owner !== undefined && (
            <span className="ml-2 font-normal text-muted-foreground">of {token.owner ?? 'a removed account'}</span>
          )}
          {broken && <Badge variant="outline" className="ml-2 text-destructive">Does not work</Badge>}
        </p>
        <p className="text-xs text-muted-foreground">
          <span className="font-mono">{token.prefix}…</span> · {tokenMay(token)}
        </p>
        <p className="text-xs text-muted-foreground">
          <span className={expiry.soon ? 'font-medium text-warning' : ''}>{broken ?? expiry.text}</span>
          {' · '}{lastUsedText(token)}
        </p>
      </div>
      <ConfirmAction
        trigger={
          <Button variant="outline" size="sm" className="h-9 text-destructive" disabled={busy}>
            <Trash2 className="mr-1.5 h-4 w-4" />
            Revoke
          </Button>
        }
        title={`Revoke the token ${token.name}?`}
        description="It stops working at once, and whatever uses it is refused from then on. This cannot be undone: make a new token if it is needed again."
        confirmLabel="Revoke the token"
        onConfirm={onRevoke}
      />
    </li>
  )
}

/** The token, shown the one time it can be. */
function ShowOnce({ token, name, onClose }: { token: string | null; name: string; onClose: () => void }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => { setCopied(false) }, [token])

  async function copy() {
    if (!token) return
    try {
      await navigator.clipboard.writeText(token)
      setCopied(true)
    } catch {
      // No clipboard (a page opened over plain http from another computer):
      // the text is selectable in the box.
      setCopied(false)
    }
  }

  return (
    // Not closed by a click outside or Escape: closing it is the end of the
    // only chance to copy the token.
    <Dialog open={!!token} onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent onInteractOutside={(e) => e.preventDefault()} onEscapeKeyDown={(e) => e.preventDefault()}>
        <DialogHeader>
          <DialogTitle>Copy the token {name} now</DialogTitle>
          <DialogDescription>
            This is the only time it is shown. The server keeps a fingerprint of it, not the token
            itself, and cannot show it again. If it is lost, revoke it and make a new one.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-2">
          <Label htmlFor="new-token-text">Token</Label>
          <Input id="new-token-text" readOnly value={token ?? ''} className="font-mono text-xs"
            onFocus={(e) => e.currentTarget.select()} />
          <p className="text-xs text-muted-foreground">
            A script sends it with every request as <span className="font-mono">Authorization: Bearer {'<token>'}</span>.
            Keep it out of the script itself: in an environment variable, or a file only the script can read.
          </p>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={copy}>
            {copied ? <Check className="mr-1.5 h-4 w-4" /> : <Copy className="mr-1.5 h-4 w-4" />}
            {copied ? 'Copied' : 'Copy'}
          </Button>
          <Button type="button" onClick={onClose}>I have copied it</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** Settings → My account: the API tokens of the signed-in account. */
export function MyApiTokens() {
  const { toast } = useToast()
  const [tokens, setTokens] = useState<ApiToken[] | null>(null)
  const [limits, setLimits] = useState<TokenLimits>({ roles: ['viewer'], default_days: 365, max_days: 3650 })
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState<number | null>(null)
  const [form, setForm] = useState<NewToken>(emptyNewToken)
  const [creating, setCreating] = useState(false)
  const [made, setMade] = useState<{ token: string; name: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const data = await listMyTokens()
      setTokens(data.tokens)
      setLimits({ roles: data.roles, default_days: data.default_days, max_days: data.max_days })
      setFailed(null)
    } catch (error) {
      setFailed(said(error, 'The tokens could not be loaded.'))
    }
  }, [])

  useEffect(() => { load() }, [load])

  const problem = newTokenProblem(form, limits)
  const set = (change: Partial<NewToken>) => setForm((f) => ({ ...f, ...change }))

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault()
    if (problem) return
    try {
      setCreating(true)
      const created = await createMyToken(newTokenBody(form))
      setMade({ token: created.token, name: created.details.name })
      setForm(emptyNewToken())
      await load()
    } catch (error) {
      toast({ title: 'Token not made', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setCreating(false)
    }
  }

  async function revoke(token: ApiToken) {
    try {
      setBusy(token.id)
      await revokeMyToken(token.id)
      toast({ title: `Token ${token.name} revoked`, description: 'It no longer works.' })
    } catch (error) {
      toast({ title: 'Token not revoked', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(null)
      await load()
    }
  }

  return (
    <Card>
      <CardContent className="space-y-5 pt-6">
        <div>
          <h3 className="text-sm font-semibold">API tokens</h3>
          <p className="text-sm text-muted-foreground">
            For scripts and other systems: an analysis job, a slow-control system, a cron job. A token
            is used instead of your password. It acts as you, with the role you give it, and you can
            take it away at any time. It cannot change passwords, accounts or the installation.
          </p>
        </div>

        {failed ? (
          <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
        ) : tokens === null ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading the tokens…
          </p>
        ) : tokens.length === 0 ? (
          <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">
            No tokens yet.
          </p>
        ) : (
          <ul className="divide-y">
            {tokens.map((token) => (
              <TokenRow key={token.id} token={token} busy={busy === token.id} onRevoke={() => revoke(token)} />
            ))}
          </ul>
        )}

        <form onSubmit={handleCreate} className="grid gap-4 border-t pt-5 sm:grid-cols-2">
          <h4 className="text-sm font-semibold sm:col-span-2">New token</h4>
          <div className="space-y-2">
            <Label htmlFor="token-name">Name</Label>
            <Input id="token-name" autoComplete="off" maxLength={64} placeholder="night-shift monitor"
              value={form.name} onChange={(e) => set({ name: e.target.value })} aria-describedby="token-name-hint" />
            <p id="token-name-hint" className="text-xs text-muted-foreground">
              What will use it. The audit trail shows it next to your name.
            </p>
          </div>
          <div className="space-y-2">
            <Label htmlFor="token-role">Role</Label>
            <Select value={form.role} onValueChange={(value) => set({ role: value as TokenRole, readOnly: value === 'viewer' ? false : form.readOnly })}>
              <SelectTrigger id="token-role"><SelectValue /></SelectTrigger>
              <SelectContent>
                {limits.roles.map((r) => <SelectItem key={r} value={r}>{ROLE_LABEL[r]}</SelectItem>)}
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground">
              {ROLE_MEANS[form.role]}. Never more than your own role, and never administrator.
            </p>
          </div>
          <div className="space-y-2">
            <Label htmlFor="token-expiry">Expires after</Label>
            <Select value={form.expiry} onValueChange={(value) => set({ expiry: value as ExpiryChoice, neverConfirmed: false })}>
              <SelectTrigger id="token-expiry"><SelectValue /></SelectTrigger>
              <SelectContent>
                {EXPIRY_CHOICES.map((c) => <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>)}
              </SelectContent>
            </Select>
            {form.expiry === 'custom' && (
              <Input aria-label="Number of days" inputMode="numeric" placeholder={`1 to ${limits.max_days}`}
                value={form.customDays} onChange={(e) => set({ customDays: e.target.value })} />
            )}
          </div>
          <div className="space-y-3 sm:pt-7">
            {form.role === 'operator' && (
              <div className="flex items-start gap-2">
                <Checkbox id="token-read-only" className="mt-0.5" checked={form.readOnly}
                  onCheckedChange={(checked) => set({ readOnly: checked === true })} />
                <Label htmlFor="token-read-only" className="grid gap-0.5 font-normal">
                  <span>Only reads</span>
                  <span className="text-xs text-muted-foreground">It sees what an operator sees and changes nothing.</span>
                </Label>
              </div>
            )}
            {form.expiry === 'never' && (
              <div className="flex items-start gap-2 rounded-md border border-warning/40 bg-warning/10 p-2">
                <Checkbox id="token-never" className="mt-0.5" checked={form.neverConfirmed}
                  onCheckedChange={(checked) => set({ neverConfirmed: checked === true })} />
                <Label htmlFor="token-never" className="grid gap-0.5 font-normal">
                  <span>This token should never expire</span>
                  <span className="text-xs text-muted-foreground">
                    It works until someone revokes it, also long after the script that used it is forgotten.
                  </span>
                </Label>
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3 sm:col-span-2">
            <Button type="submit" disabled={creating || !!problem}>
              {creating ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plus className="mr-1.5 h-4 w-4" />}
              Make the token
            </Button>
            {form.name.trim() && problem && <p className="text-xs text-muted-foreground">{problem}</p>}
          </div>
        </form>
      </CardContent>

      <ShowOnce token={made?.token ?? null} name={made?.name ?? ''} onClose={() => setMade(null)} />
    </Card>
  )
}

/** Settings → Users: every token of the installation, for its administrators. */
export function AllApiTokens() {
  const { toast } = useToast()
  const [tokens, setTokens] = useState<ApiToken[] | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState<number | null>(null)

  const load = useCallback(async () => {
    try {
      setTokens((await listAllTokens()).tokens)
      setFailed(null)
    } catch (error) {
      setFailed(said(error, 'The tokens could not be loaded.'))
    }
  }, [])

  useEffect(() => { load() }, [load])

  async function revoke(token: ApiToken) {
    try {
      setBusy(token.id)
      await revokeAnyToken(token.id)
      toast({ title: `Token ${token.name} revoked`, description: 'It no longer works.' })
    } catch (error) {
      toast({ title: 'Token not revoked', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(null)
      await load()
    }
  }

  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            <KeyRound className="h-4 w-4" aria-hidden="true" />
            API tokens of every account
          </h3>
          <p className="text-sm text-muted-foreground">
            What scripts and other systems use instead of a password. Each person makes their own
            under My account; here you can see them all and revoke any of them.
          </p>
        </div>
        {failed ? (
          <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
        ) : tokens === null ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading the tokens…
          </p>
        ) : tokens.length === 0 ? (
          <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">Nobody has made a token.</p>
        ) : (
          <ul className="divide-y">
            {tokens.map((token) => (
              <TokenRow key={token.id} token={token} busy={busy === token.id} onRevoke={() => revoke(token)} />
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  )
}
