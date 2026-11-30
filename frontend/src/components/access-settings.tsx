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
import {
  getExperimentAccess, listAccounts, setExperimentAccess,
  type AccessMember, type Account, type ExperimentAccess, type Role,
} from '@/lib/api'

// Here "administrator" is of this experiment: not the one who manages the accounts.
const ROLE_LABEL: Record<Role, string> = { viewer: 'Viewer', operator: 'Operator', admin: 'Administrator' }
const ROLE_MEANS: Record<Role, string> = {
  viewer: 'Sees everything in this experiment, changes nothing',
  operator: 'Runs this experiment: starts and stops runs, changes its settings',
  admin: 'An operator who also decides who may open this experiment',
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

/** Settings → Access: who may open this experiment, and as what. */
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
      setFailed(said(error, 'The access list could not be loaded.'))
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
      toast({ title: 'Access was not changed', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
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
        <Loader2 className="h-4 w-4 animate-spin" /> Loading the access list…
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
          The stored access list could not be used ({access.problem}). Until it is saved again, only
          administrators of the installation can open this experiment.
          {canEdit && ' Saving any change below writes a good list; the damaged file is kept beside it.'}
        </p>
      )}

      <Card>
        <CardContent className="space-y-4 pt-6">
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-1">
              <Label htmlFor="access-restricted" className="text-sm font-semibold">Only members can open this experiment</Label>
              <p className="text-sm text-muted-foreground">
                {access.restricted
                  ? 'On: an account gets in only if it is in the list below, with the role the list gives it here — whatever its role elsewhere. Everyone else is told whom to ask.'
                  : 'Off: every account of this installation can open this experiment, with its own role. The list below is kept but decides nothing until this is switched on.'}
              </p>
              {canEdit && !installationAdmin && (
                <p className="text-xs text-muted-foreground">
                  Switching it off would also end your own role here, so that is for an administrator of the installation.
                </p>
              )}
              {!canEdit && (
                <p className="text-xs text-muted-foreground">
                  {access.restricted
                    ? 'Only an administrator of this experiment, or of the installation, can change this.'
                    : 'Only an administrator of the installation can change this.'}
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
              ? 'Nobody is in the list yet: only administrators of the installation will be able to open this experiment until members are added. Everyone else who has it open loses access at once, a shift in progress included.'
              : `Only the ${members.length} listed below, and administrators of the installation, will be able to open this experiment. Everyone else who has it open loses access at once, a shift in progress included.`}
            confirmLabel="Only members"
            onConfirm={() => { change('Only members can open this experiment now', { restricted: true }) }}
          />
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Members</h3>
            <p className="text-xs text-muted-foreground">
              A name can be listed before its account exists: the person gets in once an
              administrator of the installation has created it.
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
                          ? 'Administrator of the installation: has full access whatever is chosen here'
                          : ROLE_MEANS[member.role]}
                      </p>
                    </div>
                    <Select
                      value={member.role}
                      disabled={locked}
                      onValueChange={(value) => change(`${member.username}: now ${ROLE_LABEL[value as Role].toLowerCase()} here`,
                        { members: { ...membersBody(members), [member.username]: value as Role } })}
                    >
                      <SelectTrigger className="h-9 w-40" aria-label={`Role of ${member.username} in this experiment`}>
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
                          ? 'They can no longer open this experiment; a page they have open stops working at once. Their account, and the runs they started, stay.'
                          : 'They are taken off the list. While the experiment is open to every account this changes nothing for them.'}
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
              No member is an administrator of this experiment: only administrators of the installation can change this list.
            </p>
          )}
          <p className="border-t pt-3 text-xs text-muted-foreground">
            Always have access, as administrators of the installation:{' '}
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
                      <SelectItem value={TYPED}>Someone without an account yet…</SelectItem>
                    </SelectContent>
                  </Select>
                )}
                {(!choosing || picked === TYPED) && (
                  <>
                    <Input id={choosing ? 'access-new-typed' : 'access-new-name'} autoComplete="off" value={typed}
                      aria-label={choosing ? 'Username of the account to come' : undefined}
                      onChange={(e) => setTyped(e.target.value)} aria-describedby="access-new-name-hint" />
                    <p id="access-new-name-hint" className="text-xs text-muted-foreground">
                      The username exactly as the account has, or will have, it: 3 to 64 letters, digits, dots, dashes or underscores.
                    </p>
                  </>
                )}
              </div>
              <div className="space-y-2">
                <Label htmlFor="access-new-role">Role in this experiment</Label>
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
