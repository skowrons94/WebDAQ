'use client'

import { useCallback, useEffect, useState } from 'react'
import { KeyRound, Loader2, Plus, Trash2, UserCheck, UserX } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import useAuthStore from '@/store/auth-store'
import { AllApiTokens, MyApiTokens } from '@/components/api-token-settings'
import {
  approveAccount, changeOwnPassword, createAccount, deleteAccount, listAccounts, updateAccount,
  type Account, type Role,
} from '@/lib/api'
import { formatDateTime } from '@/lib/datetime'

export const MIN_PASSWORD_LENGTH = 8

const ROLE_LABEL: Record<Role, string> = { viewer: 'Viewer', operator: 'Operator', admin: 'Administrator' }
const ROLE_MEANS: Record<Role, string> = {
  viewer: 'Sees everything, changes nothing',
  operator: 'Starts and stops runs, changes settings',
  admin: 'Operator who also manages accounts',
}

/** What the server said, or a fallback: its refusals are written for the person at the screen. */
const said = (error: unknown, fallback: string): string =>
  (error as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

/** Why these two entries cannot be used as a new password, or null when they can. */
export function passwordProblem(password: string, again: string): string | null {
  if (password.length < MIN_PASSWORD_LENGTH) return `At least ${MIN_PASSWORD_LENGTH} characters.`
  if (password !== again) return 'The two passwords differ.'
  return null
}

function NewPasswordFields({ idPrefix, password, again, onPassword, onAgain }: {
  idPrefix: string
  password: string
  again: string
  onPassword: (v: string) => void
  onAgain: (v: string) => void
}) {
  const problem = password || again ? passwordProblem(password, again) : null
  return (
    <>
      <div className="space-y-2">
        <Label htmlFor={`${idPrefix}-new`}>New password</Label>
        <Input id={`${idPrefix}-new`} type="password" autoComplete="new-password" value={password}
          onChange={(e) => onPassword(e.target.value)} aria-describedby={`${idPrefix}-hint`} />
      </div>
      <div className="space-y-2">
        <Label htmlFor={`${idPrefix}-again`}>New password, again</Label>
        <Input id={`${idPrefix}-again`} type="password" autoComplete="new-password" value={again}
          onChange={(e) => onAgain(e.target.value)} aria-describedby={`${idPrefix}-hint`} />
      </div>
      <p id={`${idPrefix}-hint`} className={`text-xs sm:col-span-2 ${problem ? 'text-destructive' : 'text-muted-foreground'}`}>
        {problem ?? `At least ${MIN_PASSWORD_LENGTH} characters.`}
      </p>
    </>
  )
}

/** Settings → My account: the password and API tokens of the signed-in account. */
export function MyAccountSettings() {
  const { toast } = useToast()
  const { username, role, isInstallationAdmin } = useAccount()
  // "Administrator" of this experiment alone is not the one who manages the accounts.
  const ofExperiment = role === 'admin' && !isInstallationAdmin
  const setToken = useAuthStore((s) => s.setToken)
  const defaultPassword = useAuthStore((s) => s.defaultPassword)
  const setDefaultPassword = useAuthStore((s) => s.setDefaultPassword)

  const [current, setCurrent] = useState('')
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const [saving, setSaving] = useState(false)

  const problem = passwordProblem(password, again)

  async function handleChange(e: React.FormEvent) {
    e.preventDefault()
    if (problem || !current) return
    try {
      setSaving(true)
      // The server ends every session of this account and hands this browser
      // a new one, so it carries on.
      const session = await changeOwnPassword(current, password)
      setToken(session.token)
      setDefaultPassword(false)
      setCurrent(''); setPassword(''); setAgain('')
      toast({ title: 'Password changed', description: 'Other browsers must log in again.' })
    } catch (error) {
      toast({ title: 'Password not changed', description: said(error, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
    <Card>
      <CardContent className="space-y-6 pt-6">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <h3 className="font-semibold">{username ?? '…'}</h3>
          {role && <Badge variant="secondary">{ofExperiment ? 'Administrator of this experiment' : ROLE_LABEL[role]}</Badge>}
          {role && <span className="text-muted-foreground">{ofExperiment ? 'Operator who also chooses the members' : ROLE_MEANS[role]}.</span>}
        </div>

        {defaultPassword && (
          <p role="alert" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
            This account still has the published default password. Change it.
          </p>
        )}

        <form onSubmit={handleChange} className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2 sm:col-span-2 sm:max-w-sm">
            <Label htmlFor="account-current">Current password</Label>
            <Input id="account-current" type="password" autoComplete="current-password" value={current}
              onChange={(e) => setCurrent(e.target.value)} />
          </div>
          <NewPasswordFields idPrefix="account" password={password} again={again}
            onPassword={setPassword} onAgain={setAgain} />
          <div className="sm:col-span-2">
            <Button type="submit" disabled={saving || !current || !!problem}>
              {saving ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <KeyRound className="mr-1.5 h-4 w-4" />}
              Change password
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
    <MyApiTokens />
    </>
  )
}

/** Settings → Users: who can log in, and as what. Administrators only. */
export function UsersSettings() {
  const { toast } = useToast()
  const me = useAccount()

  const [accounts, setAccounts] = useState<Account[] | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState<number | null>(null)

  const [name, setName] = useState('')
  const [role, setRole] = useState<Role>('operator')
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const [creating, setCreating] = useState(false)

  const [resetting, setResetting] = useState<Account | null>(null)
  const [resetPassword, setResetPassword] = useState('')
  const [resetAgain, setResetAgain] = useState('')

  const load = useCallback(async () => {
    try {
      setAccounts((await listAccounts()).users)
      setFailed(null)
    } catch (error) {
      setFailed(said(error, 'Could not load the accounts.'))
    }
  }, [])

  useEffect(() => { load() }, [load])

  const createProblem = passwordProblem(password, again)

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault()
    if (createProblem || !name.trim()) return
    try {
      setCreating(true)
      const created = await createAccount(name.trim(), password, role)
      setName(''); setPassword(''); setAgain(''); setRole('operator')
      toast({ title: `Account ${created.username} created`, description: ROLE_LABEL[created.role] })
      await load()
    } catch (error) {
      toast({ title: 'Account not created', description: said(error, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setCreating(false)
    }
  }

  /** One change to one account; the server's refusal (the last administrator…) is shown as it is. */
  async function change(account: Account, what: string, action: () => Promise<unknown>) {
    try {
      setBusy(account.id)
      await action()
      toast({ title: `${account.username} ${what}` })
    } catch (error) {
      toast({ title: `${account.username} not changed`, description: said(error, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setBusy(null)
      await load()
    }
  }

  async function handleReset(e: React.FormEvent) {
    e.preventDefault()
    if (!resetting || passwordProblem(resetPassword, resetAgain)) return
    const account = resetting
    setResetting(null)
    await change(account, 'has a new password',
      () => updateAccount(account.id, { password: resetPassword }))
    setResetPassword(''); setResetAgain('')
  }

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }

  const waiting = (accounts ?? []).filter((a) => a.pending)
  return (
    <>
      {waiting.length > 0 && (
        <Card className="border-primary/40">
          <CardContent className="space-y-3 pt-6">
            <p className="text-sm font-medium">Waiting for approval</p>
            <ul className="divide-y">
              {waiting.map((account) => <PendingAccount key={account.id} account={account} busy={busy === account.id}
                onApprove={(r) => change(account, `approved as ${ROLE_LABEL[r].toLowerCase()}`, () => approveAccount(account.id, r))}
                onRefuse={() => change(account, 'removed', () => deleteAccount(account.id))} />)}
            </ul>
          </CardContent>
        </Card>
      )}
      <Card>
        <CardContent className="pt-6">
          {accounts === null ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading…
            </p>
          ) : (
            <ul className="divide-y">
              {accounts.filter((a) => !a.pending).map((account) => {
                const self = account.id === me.id
                return (
                  <li key={account.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 first:pt-0 last:pb-0">
                    <div className="min-w-0 flex-1 basis-40">
                      <p className="truncate text-sm font-medium">
                        {account.username}{account.full_name ? ` · ${account.full_name}` : ''}
                        {self && <span className="ml-2 text-xs font-normal text-muted-foreground">(you)</span>}
                        {!account.active && <Badge variant="outline" className="ml-2">Deactivated</Badge>}
                      </p>
                      <p className="truncate text-xs text-muted-foreground">
                        {[account.email, account.last_login
                          ? `Last login ${formatDateTime(account.last_login, { seconds: true })}`
                          : 'Never logged in'].filter(Boolean).join(' · ')}
                      </p>
                    </div>
                    <Select
                      value={account.role}
                      disabled={busy === account.id}
                      onValueChange={(value) => change(account, `is now ${ROLE_LABEL[value as Role].toLowerCase()}`,
                        () => updateAccount(account.id, { role: value as Role }))}
                    >
                      <SelectTrigger className="h-9 w-40" aria-label={`Role of ${account.username}`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {(Object.keys(ROLE_LABEL) as Role[]).map((r) => (
                          <SelectItem key={r} value={r}>{ROLE_LABEL[r]}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    {/* Set apart from the role: these end sessions or lock someone out. */}
                    <div className="flex gap-1 sm:border-l sm:pl-3">
                      <Button variant="ghost" size="sm" className="h-9" disabled={busy === account.id}
                        onClick={() => { setResetPassword(''); setResetAgain(''); setResetting(account) }}>
                        <KeyRound className="mr-1.5 h-4 w-4" />
                        New password
                      </Button>
                      {account.active ? (
                        <ConfirmAction
                          trigger={
                            <Button variant="ghost" size="sm" className="h-9" disabled={self || busy === account.id}>
                              <UserX className="mr-1.5 h-4 w-4" />Deactivate
                            </Button>
                          }
                          title={`Deactivate ${account.username}?`}
                          description="It cannot log in until activated again. Nothing is deleted."
                          confirmLabel={`Deactivate ${account.username}`}
                          onConfirm={() => change(account, 'deactivated',
                            () => updateAccount(account.id, { active: false }))}
                        />
                      ) : (
                        <Button variant="ghost" size="sm" className="h-9" disabled={busy === account.id}
                          onClick={() => change(account, 'activated',
                            () => updateAccount(account.id, { active: true }))}>
                          <UserCheck className="mr-1.5 h-4 w-4" />Activate
                        </Button>
                      )}
                      <ConfirmAction
                        trigger={
                          <Button variant="ghost" size="sm" className="h-9 text-destructive" disabled={self || busy === account.id}
                            aria-label={`Remove ${account.username}`}>
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        }
                        title={`Remove the account ${account.username}?`}
                        description="Its sessions end. Its runs keep its name. Deactivate it instead to keep it."
                        confirmLabel={`Remove ${account.username}`}
                        onConfirm={() => change(account, 'removed', () => deleteAccount(account.id))}
                      />
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="pt-6">
          <form onSubmit={handleCreate} className="grid gap-4 sm:grid-cols-2">
            <h3 className="text-sm font-semibold sm:col-span-2">Add an account</h3>
            <div className="space-y-2">
              <Label htmlFor="new-user-name">Username</Label>
              <Input id="new-user-name" autoComplete="off" value={name} onChange={(e) => setName(e.target.value)}
                aria-describedby="new-user-name-hint" />
              <p id="new-user-name-hint" className="text-xs text-muted-foreground">
                3 to 64 letters, digits, dots, dashes or underscores.
              </p>
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-user-role">Role</Label>
              <Select value={role} onValueChange={(value) => setRole(value as Role)}>
                <SelectTrigger id="new-user-role"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {(Object.keys(ROLE_LABEL) as Role[]).map((r) => (
                    <SelectItem key={r} value={r}>{ROLE_LABEL[r]}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">{ROLE_MEANS[role]}.</p>
            </div>
            <NewPasswordFields idPrefix="new-user" password={password} again={again}
              onPassword={setPassword} onAgain={setAgain} />
            <div className="sm:col-span-2">
              <Button type="submit" disabled={creating || !name.trim() || !!createProblem}>
                {creating ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plus className="mr-1.5 h-4 w-4" />}
                Add account
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <AllApiTokens />

      <Dialog open={!!resetting} onOpenChange={(open) => { if (!open) setResetting(null) }}>
        <DialogContent>
          <form onSubmit={handleReset} className="grid gap-4">
            <DialogHeader>
              <DialogTitle>New password for {resetting?.username}</DialogTitle>
              <DialogDescription>
                Every browser logged in with this account must log in again.
              </DialogDescription>
            </DialogHeader>
            <NewPasswordFields idPrefix="reset" password={resetPassword} again={resetAgain}
              onPassword={setResetPassword} onAgain={setResetAgain} />
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setResetting(null)}>Cancel</Button>
              <Button type="submit" disabled={!!passwordProblem(resetPassword, resetAgain)}>Set password</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  )
}

/** A registration: who, what they wrote, the role to give, take in or remove. */
function PendingAccount({ account, busy, onApprove, onRefuse }: {
  account: Account; busy: boolean; onApprove: (role: Role) => void; onRefuse: () => void
}) {
  const [role, setRole] = useState<Role>('viewer')
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-48">
        <p className="truncate text-sm font-medium">{account.username}{account.full_name ? ` · ${account.full_name}` : ''}</p>
        <p className="truncate text-xs text-muted-foreground">
          {[account.email, account.created_at ? `registered ${formatDateTime(account.created_at)}` : null].filter(Boolean).join(' · ')}
        </p>
        {account.request_note && <p className="mt-0.5 break-words text-xs">“{account.request_note}”</p>}
      </div>
      <Select value={role} onValueChange={(v) => setRole(v as Role)}>
        <SelectTrigger className="h-9 w-40" aria-label={`Role for ${account.username}`}><SelectValue /></SelectTrigger>
        <SelectContent>
          {(['viewer', 'operator', 'admin'] as Role[]).map((r) => <SelectItem key={r} value={r}>{ROLE_LABEL[r]}</SelectItem>)}
        </SelectContent>
      </Select>
      <Button size="sm" disabled={busy} onClick={() => onApprove(role)}>Approve</Button>
      <Button size="sm" variant="ghost" disabled={busy} onClick={onRefuse}>Remove</Button>
    </li>
  )
}
