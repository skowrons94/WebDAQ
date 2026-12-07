'use client'

import { useCallback, useEffect, useState } from 'react'
import { Loader2, Plus, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { Switch } from '@/components/ui/switch'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { useQueryClient } from '@tanstack/react-query'
import { useAccount } from '@/hooks/use-account'
import { headerExperiment } from '@/lib/experiments'
import {
  answerJoinRequest, getExperimentAccess, listAccounts, setExperimentAccess,
  type AccessMember, type Account, type ExperimentAccess, type Role,
} from '@/lib/api'

// Here "administrator" is of this experiment: not the one who manages the accounts.
const ROLE_LABEL: Record<Role, string> = { viewer: 'Viewer', operator: 'Operator', admin: 'Administrator' }
// Each role by what it can do here, so the choice is made on capabilities.
const ROLE_MEANS: Record<Role, string> = {
  viewer: 'Sees runs, spectra, logbook and settings. Changes nothing',
  operator: 'Also starts and stops runs, writes in the logbook, changes settings',
  admin: 'Also chooses the members and their roles',
}
/** The choice in the "add" select that stands for a name typed by hand. */
const TYPED = ' typed'

/** What the server said, or a fallback: its refusals are written for the person at the screen. */
const said = (error: unknown, fallback: string): string =>
  (error as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

/** The list as the server takes it: {username: role}. */
export function membersBody(members: Pick<AccessMember, 'username' | 'role'>[]): Record<string, Role> {
  return Object.fromEntries(members.map((m) => [m.username, m.role]))
}

/** Settings → Access: the members of this experiment and their roles. */
export function AccessSettings() {
  const { toast } = useToast()
  const me = useAccount()
  const queryClient = useQueryClient()

  const [access, setAccess] = useState<ExperimentAccess | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirmRestrict, setConfirmRestrict] = useState(false)
  // The installation's accounts, to pick from: only its administrators may read them.
  const [accounts, setAccounts] = useState<Account[] | null>(null)

  const [picked, setPicked] = useState('')
  const [typed, setTyped] = useState('')
  const [role, setRole] = useState<Role>('operator')

  const load = useCallback(async () => {
    try {
      setAccess(await getExperimentAccess())
      setFailed(null)
    } catch (error) {
      setFailed(said(error, 'Could not load the access list.'))
    }
  }, [])

  useEffect(() => { load() }, [load])

  const installationAdmin = !!access?.installation_admin
  useEffect(() => {
    if (!installationAdmin) return
    listAccounts().then((answer) => setAccounts(answer.users)).catch(() => setAccounts(null))
  }, [installationAdmin])

  /** One change; the server's refusal (your own role…) is shown as it is. */
  async function change(what: string, body: Parameters<typeof setExperimentAccess>[0]): Promise<boolean> {
    try {
      setBusy(true)
      setAccess(await setExperimentAccess(body))
      toast({ title: what })
      // One's own role here may just have changed with the list.
      queryClient.invalidateQueries({ queryKey: ['me'] })
      return true
    } catch (error) {
      toast({ title: 'Access not changed', description: said(error, 'The server refused it.'), variant: 'destructive' })
      await load()
      return false
    } finally {
      setBusy(false)
    }
  }

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (access === null) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading…
      </p>
    )
  }

  const canEdit = access.can_edit
  const members = access.members
  const isSelf = (m: AccessMember) => !!me.username && m.username.toLowerCase() === me.username.toLowerCase()
  const listed = new Set(members.map((m) => m.username.toLowerCase()))
  // Not the installation's administrators: they get in anyway.
  const candidates = (accounts ?? []).filter((a) => a.role !== 'admin' && !listed.has(a.username.toLowerCase()))
  const choosing = accounts !== null
  const newName = (choosing && picked !== TYPED ? picked : typed).trim()
  const experimentAdmins = members.filter((m) => m.role === 'admin').length
  const experimentName = headerExperiment(me.experiment) || 'this experiment'

  async function handleAdd(e: React.FormEvent) {
    e.preventDefault()
    if (!newName) return
    const added = await change(`${newName} added as ${ROLE_LABEL[role].toLowerCase()}`,
      { members: { ...membersBody(members), [newName]: role } })
    if (added) { setPicked(''); setTyped('') }
  }

  return (
    <>
      {access.problem && (
        <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">
          The access list is damaged ({access.problem}). Only installation administrators can open this
          experiment until it is saved again.
          {canEdit && ' Any change below saves a new list.'}
        </p>
      )}

      {canEdit && (access.requests?.length ?? 0) > 0 && (
        <Card className="border-primary/40">
          <CardContent className="space-y-3 pt-6">
            <p className="text-sm font-medium">Asking to join</p>
            <ul className="divide-y">
              {access.requests!.map((q) => <JoinRequestRow key={q.username} request={q} busy={busy}
                onAnswer={async (r) => {
                  try {
                    setBusy(true)
                    setAccess(await answerJoinRequest(q.username, r))
                    toast({ title: r ? `${q.username} can open this experiment as ${ROLE_LABEL[r as Role].toLowerCase()}` : `${q.username} turned down` })
                  } catch (error) {
                    toast({ title: 'Not changed', description: said(error, 'The server refused it.'), variant: 'destructive' })
                  } finally { setBusy(false) }
                }} />)}
            </ul>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardContent className="space-y-4 pt-6">
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-1">
              <Label htmlFor="access-restricted" className="text-sm font-semibold">Only members can open this experiment</Label>
              <p className="text-sm text-muted-foreground">
                {access.restricted
                  ? 'Only the members below get in, with the role given here.'
                  : 'Every account can open it, with its own role.'}
              </p>
              {canEdit && !installationAdmin && (
                <p className="text-xs text-muted-foreground">
                  Only an installation administrator can switch this off.
                </p>
              )}
              {!canEdit && !access.restricted && (
                <p className="text-xs text-muted-foreground">
                  Only an installation administrator can switch this on.
                </p>
              )}
            </div>
            <Switch
              id="access-restricted"
              checked={access.restricted}
              disabled={busy || !canEdit || (access.restricted && !installationAdmin)}
              onCheckedChange={(checked) => {
                if (checked) setConfirmRestrict(true)
                else change('Every account can open this experiment again', { restricted: false })
              }}
            />
          </div>
          <ConfirmAction
            open={confirmRestrict}
            onOpenChange={setConfirmRestrict}
            title="Keep this experiment to its members?"
            description={members.length === 0
              ? 'The list is empty. Only installation administrators will get in. Everyone else loses access at once, a shift in progress included.'
              : `Only the ${members.length} listed and installation administrators will get in. Everyone else loses access at once, a shift in progress included.`}
            confirmLabel="Only members"
            onConfirm={() => { change('Only members can open this experiment now', { restricted: true }) }}
          />
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Members of {experimentName}</h3>
            <p className="text-xs text-muted-foreground">
              A name can be added before its account exists.
            </p>
          </div>
          {members.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nobody is listed yet.</p>
          ) : (
            <ul className="divide-y">
              {members.map((member) => {
                const self = isSelf(member)
                // Their own administration is another administrator's to take away (the server refuses too).
                const locked = !canEdit || busy || (self && !installationAdmin)
                return (
                  <li key={member.username} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 first:pt-0 last:pb-0">
                    <div className="min-w-0 flex-1 basis-40">
                      <p className="truncate text-sm font-medium">
                        {member.username}
                        {self && <span className="ml-2 text-xs font-normal text-muted-foreground">(you)</span>}
                        {!member.has_account && <Badge variant="outline" className="ml-2">No account yet</Badge>}
                        {member.has_account && member.active === false && <Badge variant="outline" className="ml-2">Deactivated</Badge>}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {member.installation_admin
                          ? 'Installation administrator. Full access whatever the role here'
                          : ROLE_MEANS[member.role]}
                      </p>
                    </div>
                    <Select
                      value={member.role}
                      disabled={locked}
                      onValueChange={(value) => change(`${member.username} is now ${ROLE_LABEL[value as Role].toLowerCase()}`,
                        { members: { ...membersBody(members), [member.username]: value as Role } })}
                    >
                      <SelectTrigger className="h-9 w-40" aria-label={`Role of ${member.username}`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {access.roles.map((r) => (
                          <SelectItem key={r} value={r}>{ROLE_LABEL[r]}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    {canEdit && (
                      <ConfirmAction
                        trigger={
                          <Button variant="ghost" size="sm" className="h-9 text-destructive" disabled={locked}
                            aria-label={`Remove ${member.username} from this experiment`}>
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        }
                        title={`Remove ${member.username} from this experiment?`}
                        description={access.restricted
                          ? 'They lose access at once. Their account and their runs stay.'
                          : 'The experiment is open to every account, so this changes nothing for them now.'}
                        confirmLabel={`Remove ${member.username}`}
                        onConfirm={() => { change(`${member.username} removed from this experiment`,
                          { members: membersBody(members.filter((m) => m.username !== member.username)) }) }}
                      />
                    )}
                  </li>
                )
              })}
            </ul>
          )}
          {access.restricted && experimentAdmins === 0 && (
            <p className="text-xs text-muted-foreground">
              No member is an administrator. Only installation administrators can change this list.
            </p>
          )}
          <p className="border-t pt-3 text-xs text-muted-foreground">
            Installation administrators, full access everywhere:{' '}
            <span className="font-medium text-foreground">{access.installation_admins.join(', ') || 'nobody'}</span>.
          </p>
        </CardContent>
      </Card>

      {canEdit && (
        <Card>
          <CardContent className="pt-6">
            <form onSubmit={handleAdd} className="grid gap-4 sm:grid-cols-2">
              <h3 className="text-sm font-semibold sm:col-span-2">Add a member</h3>
              <div className="space-y-2">
                <Label htmlFor="access-new-name">{choosing ? 'Account' : 'Username'}</Label>
                {choosing && (
                  <Select value={picked} onValueChange={setPicked}>
                    <SelectTrigger id="access-new-name"><SelectValue placeholder="Choose an account" /></SelectTrigger>
                    <SelectContent>
                      {candidates.map((a) => (
                        <SelectItem key={a.id} value={a.username}>{a.username}{a.active ? '' : ' (deactivated)'}</SelectItem>
                      ))}
                      <SelectItem value={TYPED}>No account yet…</SelectItem>
                    </SelectContent>
                  </Select>
                )}
                {(!choosing || picked === TYPED) && (
                  <>
                    <Input id={choosing ? 'access-new-typed' : 'access-new-name'} autoComplete="off" value={typed}
                      aria-label={choosing ? 'Username' : undefined}
                      onChange={(e) => setTyped(e.target.value)} aria-describedby="access-new-name-hint" />
                    <p id="access-new-name-hint" className="text-xs text-muted-foreground">
                      3 to 64 letters, digits, dots, dashes or underscores.
                    </p>
                  </>
                )}
              </div>
              <div className="space-y-2">
                <Label htmlFor="access-new-role">Role</Label>
                <Select value={role} onValueChange={(value) => setRole(value as Role)}>
                  <SelectTrigger id="access-new-role"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {access.roles.map((r) => (
                      <SelectItem key={r} value={r}>{ROLE_LABEL[r]}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">{ROLE_MEANS[role]}.</p>
              </div>
              <div className="sm:col-span-2">
                <Button type="submit" disabled={busy || !newName}>
                  {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plus className="mr-1.5 h-4 w-4" />}
                  Add member
                </Button>
              </div>
            </form>
          </CardContent>
        </Card>
      )}
    </>
  )
}

function JoinRequestRow({ request, busy, onAnswer }: {
  request: NonNullable<ExperimentAccess['requests']>[number]; busy: boolean; onAnswer: (role: string | null) => void
}) {
  const [role, setRole] = useState<Role>('viewer')
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-48">
        <p className="truncate text-sm font-medium">{request.username}{request.full_name ? ` · ${request.full_name}` : ''}</p>
        {request.note && <p className="break-words text-xs">“{request.note}”</p>}
      </div>
      <select aria-label={`Role for ${request.username}`} className="h-9 rounded-md border bg-background px-2 text-sm"
              value={role} onChange={(e) => setRole(e.target.value as Role)}>
        {(['viewer', 'operator', 'admin'] as Role[]).map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
      </select>
      <Button size="sm" disabled={busy} onClick={() => onAnswer(role)}>Let in</Button>
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => onAnswer(null)}>Turn down</Button>
    </li>
  )
}
