'use client'

import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { registerAccount, type Session } from '@/lib/api'

/**
 * Making one's own account, from the login page. Where the installation asks
 * for approval, the account waits for an administrator; where it is open, the
 * person is a viewer at once and logged in (onSession).
 */
export function RegisterForm({ approval, onSession, onBack }: {
  approval: boolean; onSession: (s: Session) => void; onBack: () => void
}) {
  const [username, setUsername] = useState('')
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [waiting, setWaiting] = useState<string | null>(null)

  const problem = password && password.length < 8 ? 'At least 8 characters.'
    : confirm && confirm !== password ? 'The two passwords differ.' : ''

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (problem || !username.trim() || !password) return
    setBusy(true); setError('')
    try {
      const out = await registerAccount({ username: username.trim(), password, full_name: fullName.trim() || undefined,
                                          email: email.trim() || undefined, note: note.trim() || undefined })
      if ('status' in out && out.status === 'pending') setWaiting(out.username)
      else onSession(out as Session)
    } catch (err) {
      setError((err as { response?: { data?: { message?: string } } })?.response?.data?.message
        ?? 'No answer from the DAQ server.')
    } finally { setBusy(false) }
  }

  if (waiting) {
    return (
      <div className="space-y-4 rounded-md border bg-muted/30 p-4 text-sm" role="status">
        <p><span className="font-medium">{waiting}</span> is made. An administrator has to approve it; you can log in after that.</p>
        <Button variant="outline" className="w-full" onClick={onBack}>Back to log in</Button>
      </div>
    )
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <div className="grid gap-1.5">
        <Label htmlFor="reg-username">User name</Label>
        <Input id="reg-username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="reg-name">Your name</Label>
        <Input id="reg-name" autoComplete="name" value={fullName} maxLength={80} onChange={(e) => setFullName(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="reg-email">E-mail</Label>
        <Input id="reg-email" type="email" autoComplete="email" value={email} maxLength={120} onChange={(e) => setEmail(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="reg-password">Password</Label>
        <Input id="reg-password" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="reg-confirm">Password again</Label>
        <Input id="reg-confirm" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required />
        {problem && <p className="text-xs text-destructive">{problem}</p>}
      </div>
      {approval && (
        <div className="grid gap-1.5">
          <Label htmlFor="reg-note">For the administrator</Label>
          <Textarea id="reg-note" value={note} maxLength={300} rows={2} onChange={(e) => setNote(e.target.value)}
                    placeholder="Who you are, which experiment" />
        </div>
      )}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <Button type="submit" className="w-full" disabled={busy || !!problem || !username.trim() || !password || confirm !== password}>
        Create account
      </Button>
      <p className="text-center text-xs text-muted-foreground">
        {approval ? 'An administrator approves new accounts.' : 'New accounts can look at everything and change nothing until an administrator gives them more.'}
        {' '}<button type="button" className="underline underline-offset-2" onClick={onBack}>Log in instead</button>
      </p>
    </form>
  )
}
