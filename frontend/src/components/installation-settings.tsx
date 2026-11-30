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
  browser: "Each person's own (the browser's)",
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
    const saved = data.time_zone || 'browser'
    setZoneChoice(saved === 'browser' || saved === 'UTC' ? saved : 'zone')
    setZone(saved === 'browser' || saved === 'UTC' ? '' : saved)
  }

  useEffect(() => {
    getSiteSettings()
      .then(show)
      .catch((error) => setFailed(said(error, 'The installation settings could not be loaded.')))
  }, [])

  /** One change, saved at once; every page then follows it. */
  async function change(what: Parameters<typeof setSiteSettings>[0], done: string) {
    try {
      setBusy(true)
      show(await setSiteSettings(what))
      await reloadSite(true)
      toast({ title: done })
    } catch (error) {
      toast({ title: 'Not saved', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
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
      toast({ title: 'The logo was not changed', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
      if (logoInput.current) logoInput.current.value = ''
    }
  }

  function chooseLogo(file: File | undefined) {
    if (!file || !settings) return
    if (file.size > settings.logo_max_bytes) {
      toast({
        title: 'The logo was not changed',
        description: `The file is ${Math.round(file.size / 1024)} kB; a logo is at most ${Math.round(settings.logo_max_bytes / 1024)} kB.`,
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
      toast({ title: 'The template was not changed', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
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
      toast({ title: 'The guide could not be opened', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
      setBusy(false)
    }
  }

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (!settings) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading the installation settings…
      </p>
    )
  }

  return (
    <>
      <Card>
        <CardContent className="space-y-3 pt-6">
          <h3 className="text-sm font-semibold">Name</h3>
          <form className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => { e.preventDefault(); change({ name }, 'Name changed') }}>
            <div className="min-w-0 flex-1 basis-60 space-y-1.5">
              <Label htmlFor="site-name">What the pages call this program</Label>
              <Input id="site-name" value={name} maxLength={40} onChange={(e) => setName(e.target.value)} />
            </div>
            <Button type="submit" disabled={busy || !name.trim() || name.trim() === settings.name}>Save</Button>
          </form>
          <p className="text-xs text-muted-foreground">
            Shown in the header, the browser tab and on the login page, and used to sign a drafted
            logbook entry and a test notification.
          </p>
          <form className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => { e.preventDefault(); change({ organisation }, organisation.trim() ? 'Organisation saved' : 'Organisation removed') }}>
            <div className="min-w-0 flex-1 basis-60 space-y-1.5">
              <Label htmlFor="site-organisation">Laboratory or institute (optional)</Label>
              <Input id="site-organisation" value={organisation} maxLength={100}
                placeholder="For example: Institute of Nuclear Physics, Accelerator Laboratory"
                onChange={(e) => setOrganisation(e.target.value)} />
            </div>
            <Button type="submit" disabled={busy || organisation.trim() === (settings.organisation ?? '')}>Save</Button>
          </form>
          <p className="text-xs text-muted-foreground">
            Shown under the name on the login page, and named as the publisher of a run that is
            packaged for a data repository.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Logo and colour</h3>
            <p className="text-sm text-muted-foreground">
              The laboratory&apos;s own mark next to the name, and the colour of links and buttons.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-4">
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
                {settings.logo ? 'Replace the logo' : 'Choose a logo'}
              </Button>
              {settings.logo && (
                <Button type="button" variant="outline" disabled={busy}
                  onClick={() => logo(deleteSiteLogo, 'Logo removed')}>
                  <Trash2 className="mr-1.5 h-4 w-4" />
                  Remove
                </Button>
              )}
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            A PNG, JPEG, GIF, WebP or SVG image of at most {Math.round(settings.logo_max_bytes / 1024)} kB.
            It is shown on the login page, so anybody who can reach this server can see it. An SVG must
            be a plain drawing: one with scripts, styles, links or embedded images is refused.
          </p>
          <form className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => { e.preventDefault(); change({ accent }, accent ? 'Colour changed' : 'Built-in colour restored') }}>
            <div className="space-y-1.5">
              <Label htmlFor="site-accent">Accent colour</Label>
              <div className="flex items-center gap-2">
                <input id="site-accent" type="color" className="h-9 w-12 cursor-pointer rounded border bg-background p-1"
                  value={isAccent(accent) ? accent : '#be185d'} onChange={(e) => setAccent(e.target.value)} />
                <Input aria-label="Accent colour as #rrggbb" className="w-28 font-mono" value={accent} maxLength={7}
                  placeholder="built-in" onChange={(e) => setAccent(e.target.value.trim())} />
              </div>
            </div>
            <Button type="submit" disabled={busy || accent === (settings.accent ?? '') || (accent !== '' && !isAccent(accent))}>
              Save
            </Button>
            {settings.accent && (
              <Button type="button" variant="outline" disabled={busy}
                onClick={() => change({ accent: '' }, 'Built-in colour restored')}>
                Use the built-in colour
              </Button>
            )}
          </form>
          {accent !== '' && !isAccent(accent) && (
            <p role="alert" className="text-xs text-destructive">Write the colour as #rrggbb, for example #1d4ed8.</p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Dates and times</h3>
            <p className="text-sm text-muted-foreground">
              How the pages show them. What is stored and what is exported does not change with
              this: exported times always carry their offset from UTC.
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
                  <SelectItem value="browser">Each person&apos;s own (the browser&apos;s)</SelectItem>
                  <SelectItem value="UTC">UTC for everybody</SelectItem>
                  <SelectItem value="zone">One time zone for everybody…</SelectItem>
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
                  Not a time zone this browser knows. Write it as Region/City, for example Europe/Rome.
                </p>
              )}
              <p className="text-xs text-muted-foreground">
                With one time zone, a collaborator elsewhere reads the same clock as the people at
                the experiment.
              </p>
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
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Modules</h3>
            <p className="text-sm text-muted-foreground">
              What this laboratory uses. A module that is switched off is not offered anywhere in the
              pages; nothing it had stored is removed, and switching it on again brings it back.
            </p>
          </div>
          <ul className="space-y-3">
            {settings.available_modules.map((module) => (
              <li key={module.key} className="flex items-start gap-3">
                <Checkbox id={`module-${module.key}`} className="mt-0.5" disabled={busy}
                  checked={settings.modules[module.key] !== false}
                  onCheckedChange={(checked) => change({ modules: { [module.key]: checked === true } },
                    `${module.label} ${checked === true ? 'switched on' : 'switched off'}`)} />
                <Label htmlFor={`module-${module.key}`} className="grid gap-0.5 font-normal">
                  <span className="font-medium">{module.label}</span>
                  <span className="text-xs text-muted-foreground">{module.description}</span>
                </Label>
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <div>
            <h3 className="text-sm font-semibold">What a new experiment starts with</h3>
            <p className="text-sm text-muted-foreground">
              No instrument address or server name is built into the program. Set up one experiment
              the way this laboratory&apos;s set-up is — the current module, the monitoring server, the
              logbook, the notifications, the run types and parameters — and save it here. Every
              experiment started in a new working directory then begins with those settings.
              Experiments that already exist are not changed.
            </p>
          </div>
          {settings.template.length === 0 ? (
            <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">
              No template saved: a new experiment starts unconfigured.
            </p>
          ) : (
            <p className="rounded-md border bg-muted/30 p-3 text-sm">
              A new experiment starts with this laboratory&apos;s{' '}
              {settings.template.map((file) => TEMPLATE_FILE_MEANS[file] ?? file).join(', ')}.
            </p>
          )}
          <div className="flex flex-wrap gap-3">
            <ConfirmAction
              trigger={
                <Button disabled={busy}>
                  <Save className="mr-1.5 h-4 w-4" />
                  Use this experiment&apos;s settings as the template
                </Button>
              }
              variant="default"
              title="Make this experiment the template?"
              description="The settings of the experiment the DAQ server is running now replace the saved template. The boards, the run number, the calibrations, the dashboard layout and the accumulated charge are not part of it."
              confirmLabel="Save as the template"
              onConfirm={() => template(saveExperimentTemplate, 'Template saved')}
            />
            {settings.template.length > 0 && (
              <ConfirmAction
                trigger={
                  <Button variant="outline" disabled={busy}>
                    <Trash2 className="mr-1.5 h-4 w-4" />
                    Remove the template
                  </Button>
                }
                title="Remove the template?"
                description="New experiments will start unconfigured again. Experiments that already exist keep their settings."
                confirmLabel="Remove the template"
                onConfirm={() => template(clearExperimentTemplate, 'Template removed')}
              />
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-3 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Setup guide</h3>
            <p className="text-sm text-muted-foreground">
              The steps a new installation is walked through: names, modules, hardware, what is
              recorded with a run, where the data goes, accounts and a test run. Going through it
              again changes nothing by itself; each step shows what is set now.
            </p>
          </div>
          <Button variant="outline" disabled={busy} onClick={runGuideAgain}>
            <ListChecks className="mr-1.5 h-4 w-4" />
            Run the setup guide again
          </Button>
        </CardContent>
      </Card>

      <UpdateCheckSettings enabled={settings.update_check} repository={settings.update_repository} busy={busy}
        onEnabled={(on) => change({ update_check: on }, on ? 'Update check switched on' : 'Update check switched off')} />
    </>
  )
}
