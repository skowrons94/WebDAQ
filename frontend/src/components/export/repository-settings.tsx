'use client'

import { useCallback, useEffect, useState } from 'react'
import { CheckCircle2, Loader2, PlugZap, XCircle } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { getExportOptions, getRepository, setExportKeepDays, setRepository, testRepository } from '@/lib/api'
import { repositoryChoice, repositoryName, type RepositoryChoice, type RepositorySettings as Settings } from '@/lib/export'
import { serverMessage } from '@/lib/logbook'

const NONE = '-'

/**
 * Settings, Data repository (administrators of the experiment): where runs
 * are deposited to get a DOI, with which access token, and how long exports
 * are kept on the acquisition computer.
 */
export function RepositorySettings() {
  const { toast } = useToast()
  const { isExperimentAdmin, role } = useAccount()
  const [settings, setSettings] = useState<Settings | null>(null)
  const [failed, setFailed] = useState('')
  const [choice, setChoice] = useState<RepositoryChoice>('sandbox')
  const [address, setAddress] = useState('')
  const [isTest, setIsTest] = useState(false)
  const [token, setToken] = useState('')
  const [community, setCommunity] = useState('')
  const [license, setLicense] = useState(NONE)
  const [keepDays, setKeepDays] = useState('14')
  const [busy, setBusy] = useState(false)
  const [tried, setTried] = useState<{ ok: boolean; message: string } | null>(null)

  const show = useCallback((s: Settings) => {
    setSettings(s)
    setChoice(repositoryChoice(s))
    setAddress(s.base_url)
    setIsTest(s.test)
    setToken('')
    setCommunity(s.community)
    setLicense(s.default_license || NONE)
  }, [])

  useEffect(() => {
    if (!isExperimentAdmin) return
    getRepository().then(show).catch((e) => setFailed(serverMessage(e, 'Could not read the settings.')))
    getExportOptions().then((o) => setKeepDays(String(o.keep_days))).catch(() => { /* shown as 14 */ })
  }, [isExperimentAdmin, show])

  if (role !== undefined && !isExperimentAdmin) {
    return (
      <p className="rounded-md border p-3 text-sm text-muted-foreground">
        An administrator of this experiment sets the repository and its token.
      </p>
    )
  }
  if (failed) return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  if (!settings) {
    return <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading…</p>
  }

  const baseUrl = choice === 'sandbox' ? settings.sandbox : choice === 'production' ? settings.production : address.trim()
  const moved = baseUrl !== settings.base_url

  async function save() {
    if (!settings) return
    setBusy(true)
    setTried(null)
    try {
      const change: Parameters<typeof setRepository>[0] = {
        base_url: baseUrl, community: community.trim(), default_license: license === NONE ? '' : license,
        test: choice === 'other' ? isTest : false,
      }
      if (token.trim()) change.token = token.trim()
      show(await setRepository(change))
      toast({ title: 'Repository settings saved' })
    } catch (e) {
      toast({ title: 'Not saved', description: serverMessage(e, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function forgetToken() {
    setBusy(true)
    try {
      show(await setRepository({ token: '' }))
      toast({ title: 'Access token removed' })
    } catch (e) {
      toast({ title: 'Not removed', description: serverMessage(e, 'The server refused.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function test() {
    setBusy(true)
    try {
      setTried(await testRepository())
    } catch (e) {
      setTried({ ok: false, message: serverMessage(e, 'The server did not answer.') })
    } finally {
      setBusy(false)
    }
  }

  async function saveKeepDays() {
    const days = Number(keepDays)
    if (!Number.isInteger(days) || days < 1) {
      toast({ title: 'Not saved', description: 'Use a whole number of days, at least 1.', variant: 'destructive' })
      return
    }
    try {
      await setExportKeepDays(days)
      toast({ title: `Exports are kept for ${days} days` })
    } catch (e) {
      toast({ title: 'Not saved', description: serverMessage(e, 'The server refused.'), variant: 'destructive' })
    }
  }

  return (
    <>
      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Repository</h3>
            <p className="text-sm text-muted-foreground">
              WebDAQ uploads a draft. Someone publishes it on the repository, which makes the DOI public.
            </p>
          </div>
          <fieldset className="grid gap-2">
            <legend className="sr-only">Repository</legend>
            {([
              ['sandbox', 'Zenodo sandbox', `${settings.sandbox}. For trying out. Records are not kept and DOIs are not real.`],
              ['production', 'Zenodo', `${settings.production}. Real DOIs. Published records stay public for good.`],
              ['other', 'Another repository', 'Any InvenioRDM repository.'],
            ] as [RepositoryChoice, string, string][]).map(([value, label, hint]) => (
              <label key={value} className="flex items-start gap-2">
                <input type="radio" name="repository-choice" className="mt-1" checked={choice === value} onChange={() => setChoice(value)} />
                <span className="grid gap-0.5 text-sm">
                  <span className="font-medium">{label}</span>
                  <span className="text-xs text-muted-foreground">{hint}</span>
                </span>
              </label>
            ))}
          </fieldset>
          {choice === 'other' && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor="repository-address">Address</Label>
                <Input id="repository-address" value={address} onChange={(e) => setAddress(e.target.value)}
                  placeholder="https://data.example.org" className="font-mono" />
              </div>
              <div className="flex items-start gap-2 sm:pt-7">
                <Checkbox id="repository-test" className="mt-0.5" checked={isTest} onCheckedChange={(on) => setIsTest(on === true)} />
                <Label htmlFor="repository-test" className="grid gap-0.5 font-normal">
                  <span>Test repository</span>
                  <span className="text-xs text-muted-foreground">DOIs are not real. Simulated runs may be sent.</span>
                </Label>
              </div>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="grid gap-1.5 sm:col-span-2">
              <Label htmlFor="repository-token">Access token</Label>
              <Input id="repository-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)}
                placeholder={settings.has_token && !moved ? `Set, ${settings.token_hint}. Leave empty to keep.` : ''}
                className="font-mono" />
              <p className="text-xs text-muted-foreground">
                Scopes deposit:write and deposit:actions. Drafts are made in its account&apos;s name.
                {moved && settings.has_token ? ' The current token is not carried over to the new address.' : ''}
              </p>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="repository-community">Community (optional)</Label>
              <Input id="repository-community" value={community} onChange={(e) => setCommunity(e.target.value)} placeholder="Short name" />
              <p className="text-xs text-muted-foreground">Published when its curators accept the deposit.</p>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="repository-license">Licence if the experiment has none</Label>
              <Select value={license} onValueChange={setLicense}>
                <SelectTrigger id="repository-license"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value={NONE}>Not chosen</SelectItem>
                  {settings.licenses.map((l) => <SelectItem key={l.id} value={l.id}>{l.id}</SelectItem>)}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">Creators come from the experiment description.</p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={save} disabled={busy || (choice === 'other' && !address.trim())}>
              {busy && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />} Save
            </Button>
            <Button variant="outline" onClick={test} disabled={busy || moved || !settings.has_token}
              title={moved ? 'Save first' : undefined}>
              <PlugZap className="mr-1.5 h-4 w-4" /> Try the token
            </Button>
            {settings.has_token && <Button variant="ghost" onClick={forgetToken} disabled={busy}>Remove token</Button>}
          </div>
          {tried && (
            <p role="status" className={`flex items-start gap-2 text-sm ${tried.ok ? 'text-emerald-700 dark:text-emerald-400' : 'text-destructive'}`}>
              {tried.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0" />} {tried.message}
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            Now {repositoryName(settings.base_url)}{settings.test ? ', test' : ''}, {settings.has_token ? 'with a token' : 'no token yet'}.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <h3 className="text-sm font-semibold">Exports on the DAQ computer</h3>
          <div className="flex flex-wrap items-end gap-2">
            <div className="grid gap-1.5">
              <Label htmlFor="export-keep-days">Delete exports after (days)</Label>
              <Input id="export-keep-days" type="number" min={1} className="w-32" value={keepDays} onChange={(e) => setKeepDays(e.target.value)} />
            </div>
            <Button variant="outline" onClick={saveKeepDays}>Save</Button>
          </div>
          <p className="text-xs text-muted-foreground">
            Exports are not in the backups.
          </p>
        </CardContent>
      </Card>
    </>
  )
}
