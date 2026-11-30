'use client'

import { useEffect, useState } from 'react'
import { useRouter } from 'next/navigation'
import { ListChecks, Loader2, Save, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Checkbox } from '@/components/ui/checkbox'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useToast } from '@/components/ui/use-toast'
import useSiteStore from '@/store/site-store'
import { UpdateCheckSettings } from '@/components/update-check-settings'
import {
  clearExperimentTemplate, getSiteSettings, saveExperimentTemplate, setSetupGuide, setSiteSettings, type SiteSettings,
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
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    getSiteSettings()
      .then((data) => { setSettings(data); setName(data.name) })
      .catch((error) => setFailed(said(error, 'The installation settings could not be loaded.')))
  }, [])

  /** One change, saved at once; every page then follows it. */
  async function change(what: { name?: string; modules?: Record<string, boolean>; update_check?: boolean }, done: string) {
    try {
      setBusy(true)
      const saved = await setSiteSettings(what)
      setSettings(saved)
      setName(saved.name)
      await reloadSite(true)
      toast({ title: done })
    } catch (error) {
      toast({ title: 'Not saved', description: said(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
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
          <p className="text-xs text-muted-foreground">Shown in the header, the browser tab and on the login page.</p>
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
