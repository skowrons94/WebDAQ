'use client'

import { useEffect, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import { ListChecks, Loader2, Save, Trash2, Upload } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Checkbox } from '@/components/ui/checkbox'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useToast } from '@/components/ui/use-toast'
import useSiteStore from '@/store/site-store'
import { UpdateCheckSettings } from '@/components/update-check-settings'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { SiteLogo } from '@/components/site-logo'
import { isAccent } from '@/lib/accent'
import { DEFAULT_SITE_SYMBOL, SITE_SYMBOLS, siteSymbol } from '@/lib/site-symbols'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { formatDateTime, knownTimeZone, type DateFormat } from '@/lib/datetime'
import {
  clearExperimentTemplate, deleteSiteLogo, getSiteSettings, saveExperimentTemplate, setSetupGuide, setSiteLogo,
  setSiteSettings, type SiteSettings,
} from '@/lib/api'

const said = (error: unknown, fallback: string): string =>
  (error as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

// What each template file holds, as an operator would name it.
const TEMPLATE_FILE_MEANS: Record<string, string> = {
  'current.json': 'current module',
  'tetram.json': 'TetrAMM settings',
  'rbd9103.json': 'RBD 9103 settings',
  'stats.json': 'monitoring server and metrics',
  'run_fields.json': 'run types and parameters',
  'elog_settings.json': 'logbook (ELOG)',
  'grafana_settings.json': 'Grafana',
  'telegram_settings.json': 'Telegram notifications',
  'zulip_settings.json': 'Zulip notifications',
  'alerts.json': 'alert rules',
}

// How each date format writes one moment, shown next to its name.
const DATE_FORMAT_NAMES: Record<DateFormat, string> = {
  browser: "Each browser's own",
  iso: 'Year-month-day, 24 hours',
  dmy: 'Day/month/year, 24 hours',
  mdy: 'Month/day/year, AM and PM',
}
const SAMPLE_MOMENT = new Date(2026, 9, 22, 15, 45)

/**
 * Settings → Installation (administrators): what this laboratory sets once,
 * for every experiment — the program's name, the modules it uses, and the
 * settings a new experiment starts with.
 */
export function InstallationSettings() {
  const { toast } = useToast()
  const reloadSite = useSiteStore((s) => s.load)
  const router = useRouter()

  const [settings, setSettings] = useState<SiteSettings | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [organisation, setOrganisation] = useState('')
  const [accent, setAccent] = useState('')
  const [symbol, setSymbol] = useState(DEFAULT_SITE_SYMBOL)
  const [zoneChoice, setZoneChoice] = useState<'browser' | 'UTC' | 'zone'>('browser')
  const [zone, setZone] = useState('')
  const [busy, setBusy] = useState(false)
  const logoInput = useRef<HTMLInputElement>(null)

  /** The fields that are typed follow what the server holds. */
  function show(data: SiteSettings) {
    setSettings(data)
    setName(data.name)
    setOrganisation(data.organisation ?? '')
    setAccent(data.accent ?? '')
    setSymbol(data.symbol ?? DEFAULT_SITE_SYMBOL)
    const saved = data.time_zone || 'browser'
    setZoneChoice(saved === 'browser' || saved === 'UTC' ? saved : 'zone')
    setZone(saved === 'browser' || saved === 'UTC' ? '' : saved)
  }

  useEffect(() => {
    getSiteSettings()
      .then(show)
      .catch((error) => setFailed(said(error, 'Could not load the installation settings.')))
  }, [])

  /** One change, saved at once; every page then follows it. */
  async function change(what: Parameters<typeof setSiteSettings>[0], done: string) {
    try {
      setBusy(true)
      show(await setSiteSettings(what))
      await reloadSite(true)
      toast({ title: done })
    } catch (error) {
      toast({ title: 'Not saved', description: said(error, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  async function logo(action: () => Promise<SiteSettings>, done: string) {
    try {
      setBusy(true)
      show(await action())
      await reloadSite(true)
      toast({ title: done })
    } catch (error) {
      toast({ title: 'Logo not changed', description: said(error, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
      if (logoInput.current) logoInput.current.value = ''
    }
  }

  function chooseLogo(file: File | undefined) {
    if (!file || !settings) return
    if (file.size > settings.logo_max_bytes) {
      toast({
        title: 'Logo not changed',
        description: `${Math.round(file.size / 1024)} kB is over the ${Math.round(settings.logo_max_bytes / 1024)} kB limit.`,
        variant: 'destructive',
      })
      if (logoInput.current) logoInput.current.value = ''
      return
    }
    logo(() => setSiteLogo(file), 'Logo changed')
  }

  async function template(action: () => Promise<{ template: string[] }>, done: string) {
    try {
      setBusy(true)
      const result = await action()
      setSettings((s) => (s ? { ...s, template: result.template } : s))
      toast({ title: done })
    } catch (error) {
      toast({ title: 'Template not changed', description: said(error, 'The server refused it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  /** From its first step; the choices made so far are shown and can be kept. */
  async function runGuideAgain() {
    try {
      setBusy(true)
      await setSetupGuide({ status: 'pending', restart: true })
      router.push('/setup')
    } catch (error) {
      toast({ title: 'Could not open the guide', description: said(error, 'The server refused it.'), variant: 'destructive' })
      setBusy(false)
    }
  }

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (!settings) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading…
      </p>
    )
  }

  const Preview = siteSymbol(symbol)

  return (
    <>
      {/* Identity: what the pages, the login page and a deposit call this
          laboratory. One Save for the typed fields; the logo is a file and
          goes up at once. */}
      <Card>
        <CardContent className="space-y-4 pt-6">
          <h3 className="text-sm font-semibold">Identity</h3>
          <form className="grid gap-4 sm:grid-cols-2"
            onSubmit={(e) => {
              e.preventDefault()
              change({ name: name.trim(), organisation, accent, symbol }, 'Identity saved')
            }}>
            <div className="space-y-1.5">
              <Label htmlFor="site-name">Program name</Label>
              <Input id="site-name" value={name} maxLength={40} onChange={(e) => setName(e.target.value)} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="site-organisation">Laboratory or institute (optional)</Label>
              <Input id="site-organisation" value={organisation} maxLength={100}
                onChange={(e) => setOrganisation(e.target.value)} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="site-accent">Accent colour</Label>
              <div className="flex flex-wrap items-center gap-2">
                <input id="site-accent" type="color" className="h-9 w-12 cursor-pointer rounded border bg-background p-1"
                  value={isAccent(accent) ? accent : '#be185d'} onChange={(e) => setAccent(e.target.value)} />
                <Input aria-label="Accent colour" className="w-28 font-mono" value={accent} maxLength={7}
                  placeholder="built-in" onChange={(e) => setAccent(e.target.value.trim())} />
                {accent && (
                  <Button type="button" variant="ghost" size="sm" onClick={() => setAccent('')}>Built-in</Button>
                )}
              </div>
              {accent !== '' && !isAccent(accent) && (
                <p role="alert" className="text-xs text-destructive">Use #rrggbb.</p>
              )}
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <Label id="site-symbol-label">Symbol</Label>
              <ToggleGroup type="single" variant="outline" value={symbol} aria-labelledby="site-symbol-label"
                onValueChange={(v) => v && setSymbol(v)} className="flex-wrap justify-start">
                {settings.symbols.filter((key) => SITE_SYMBOLS[key]).map((key) => {
                  const { icon: Icon, label } = SITE_SYMBOLS[key]
                  return (
                    <ToggleGroupItem key={key} value={key} aria-label={label} title={label} className="h-10 w-10 p-0">
                      <Icon className="h-5 w-5" />
                    </ToggleGroupItem>
                  )
                })}
              </ToggleGroup>
              <p className="flex items-center gap-2 pt-1 text-sm">
                <span className="text-xs text-muted-foreground">Header:</span>
                <Preview className="h-6 w-6 text-primary" aria-hidden="true" />
                <span className="font-semibold">{name.trim() || settings.name}</span>
              </p>
              {settings.logo && (
                <p className="text-xs text-muted-foreground">The uploaded logo is shown instead. Remove it to use the symbol.</p>
              )}
            </div>
            <div className="sm:col-span-2">
              <Button type="submit"
                disabled={busy || !name.trim() || (accent !== '' && !isAccent(accent))
                  || (name.trim() === settings.name && organisation.trim() === (settings.organisation ?? '')
                      && accent === (settings.accent ?? '') && symbol === (settings.symbol ?? DEFAULT_SITE_SYMBOL))}>
                Save
              </Button>
            </div>
          </form>
          <div className="flex flex-wrap items-center gap-4 border-t pt-4">
            <div className="flex h-16 w-28 items-center justify-center rounded-md border bg-muted/30 p-2">
              <SiteLogo className="h-12 w-auto max-w-full" />
            </div>
            <div className="flex flex-wrap gap-2">
              <input ref={logoInput} type="file" className="sr-only" id="site-logo-file" tabIndex={-1}
                accept="image/png,image/jpeg,image/gif,image/webp,image/svg+xml"
                aria-label="Logo image file"
                onChange={(e) => chooseLogo(e.target.files?.[0])} />
              <Button type="button" variant="outline" disabled={busy} onClick={() => logoInput.current?.click()}>
                <Upload className="mr-1.5 h-4 w-4" />
                {settings.logo ? 'Replace logo' : 'Choose logo'}
              </Button>
              {settings.logo && (
                <Button type="button" variant="ghost" disabled={busy}
                  onClick={() => logo(deleteSiteLogo, 'Logo removed')}>
                  <Trash2 className="mr-1.5 h-4 w-4" />
                  Remove
                </Button>
              )}
            </div>
            <p className="min-w-0 flex-1 basis-56 text-xs text-muted-foreground">
              PNG, JPEG, GIF, WebP or SVG, at most {Math.round(settings.logo_max_bytes / 1024)} kB.
            </p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Modules</h3>
            <p className="text-sm text-muted-foreground">
              Switching a module off hides it. Its data stay.
            </p>
          </div>
          <ul className="space-y-3">
            {settings.available_modules.map((module) => (
              <li key={module.key} className="flex items-start gap-3">
                <Checkbox id={`module-${module.key}`} className="mt-0.5" disabled={busy}
                  checked={settings.modules[module.key] !== false}
                  onCheckedChange={(checked) => change({ modules: { [module.key]: checked === true } },
                    `${module.label} ${checked === true ? 'on' : 'off'}`)} />
                <Label htmlFor={`module-${module.key}`} className="grid gap-0.5 font-normal">
                  <span className="font-medium">{module.label}</span>
                  <span className="text-xs text-muted-foreground">{module.description}</span>
                </Label>
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>

      {/* Defaults: how every page shows time, and what a new experiment starts with. */}
      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Defaults</h3>
            <p className="text-sm text-muted-foreground">
              Display only. Stored times keep their UTC offset.
            </p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="site-time-zone">Time zone</Label>
              <Select value={zoneChoice} disabled={busy}
                onValueChange={(value) => {
                  const choice = value as 'browser' | 'UTC' | 'zone'
                  setZoneChoice(choice)
                  if (choice !== 'zone') change({ time_zone: choice }, 'Time zone changed')
                }}>
                <SelectTrigger id="site-time-zone"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="browser">Each browser&apos;s own</SelectItem>
                  <SelectItem value="UTC">UTC</SelectItem>
                  <SelectItem value="zone">Fixed time zone…</SelectItem>
                </SelectContent>
              </Select>
              {zoneChoice === 'zone' && (
                <form className="flex items-end gap-2 pt-1"
                  onSubmit={(e) => { e.preventDefault(); change({ time_zone: zone.trim() }, 'Time zone changed') }}>
                  <Input aria-label="Time zone name" value={zone} placeholder="Europe/Rome"
                    onChange={(e) => setZone(e.target.value)} />
                  <Button type="submit"
                    disabled={busy || !zone.trim() || !knownTimeZone(zone.trim()) || zone.trim() === settings.time_zone}>
                    Save
                  </Button>
                </form>
              )}
              {zoneChoice === 'zone' && zone.trim() !== '' && !knownTimeZone(zone.trim()) && (
                <p role="alert" className="text-xs text-destructive">
                  Unknown time zone. Use Region/City.
                </p>
              )}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="site-date-format">Date format</Label>
              <Select value={settings.date_format} disabled={busy}
                onValueChange={(value) => change({ date_format: value }, 'Date format changed')}>
                <SelectTrigger id="site-date-format"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {(Object.keys(DATE_FORMAT_NAMES) as DateFormat[]).map((format) => (
                    <SelectItem key={format} value={format}>
                      {DATE_FORMAT_NAMES[format]}
                      {format !== 'browser' && ` — ${formatDateTime(SAMPLE_MOMENT, { display: { timeZone: 'browser', dateFormat: format } })}`}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                Now: {formatDateTime(new Date())}
                {settings.time_zone !== 'browser' ? ` (${settings.time_zone})` : ''}
              </p>
            </div>
          </div>

          <div className="space-y-3 border-t pt-4">
            <div>
              <h4 className="text-sm font-medium">Template for new experiments</h4>
              <p className="text-sm text-muted-foreground">
                {settings.template.length === 0
                  ? 'None. New experiments start unconfigured.'
                  : `Holds the ${settings.template.map((file) => TEMPLATE_FILE_MEANS[file] ?? file).join(', ')}.`}
              </p>
            </div>
            <div className="flex flex-wrap gap-3">
              <ConfirmAction
                trigger={
                  <Button variant="outline" disabled={busy}>
                    <Save className="mr-1.5 h-4 w-4" />
                    Save this experiment as template
                  </Button>
                }
                variant="default"
                title="Make this experiment the template?"
                description="Replaces the saved template for every new experiment. Boards, run number, calibrations, dashboard layout and charge are not included."
                confirmLabel="Save as template"
                onConfirm={() => template(saveExperimentTemplate, 'Template saved')}
              />
              {settings.template.length > 0 && (
                <ConfirmAction
                  trigger={
                    <Button variant="ghost" disabled={busy}>
                      <Trash2 className="mr-1.5 h-4 w-4" />
                      Remove template
                    </Button>
                  }
                  title="Remove the template?"
                  description="New experiments start unconfigured. Existing ones keep their settings."
                  confirmLabel="Remove"
                  onConfirm={() => template(clearExperimentTemplate, 'Template removed')}
                />
              )}
            </div>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-2 pt-6">
          <Label htmlFor="site-registration">New accounts</Label>
          <Select value={settings.registration ?? 'approval'} disabled={busy}
                  onValueChange={(v) => change({ registration: v as 'off' | 'approval' | 'open' }, 'Saved')}>
            <SelectTrigger id="site-registration" className="w-full sm:w-80"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="approval">People register, an administrator approves</SelectItem>
              <SelectItem value="open">People register and are viewers at once</SelectItem>
              <SelectItem value="off">Only administrators make accounts</SelectItem>
            </SelectContent>
          </Select>
          <p className="text-xs text-muted-foreground">
            Registering is on the login page. A new account never gets more than viewer by itself.
          </p>
        </CardContent>
      </Card>

      <UpdateCheckSettings enabled={settings.update_check} repository={settings.update_repository} busy={busy}
        onEnabled={(on) => change({ update_check: on }, on ? 'Update check on' : 'Update check off')}>
        <Button variant="outline" className="w-fit" disabled={busy} onClick={runGuideAgain}>
          <ListChecks className="mr-1.5 h-4 w-4" />
          Review setup guide
        </Button>
      </UpdateCheckSettings>
    </>
  )
}
