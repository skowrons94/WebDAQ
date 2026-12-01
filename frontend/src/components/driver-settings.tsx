'use client'

// Settings → Digitizer drivers: the drivers this installation has (built in
// and added), the plug-in files behind the added ones, and installing a new
// file. A plug-in is Python that runs inside the DAQ server, so installing
// one is for the installation's administrators and asks for their word that
// the file is trusted (the server refuses everyone else).
import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useToast } from '@/components/ui/use-toast'
import { Trash2, TriangleAlert, Upload } from 'lucide-react'
import {
  getDaqDrivers, getPlugins, installPlugin, removePlugin,
  type DaqDriver, type PluginInstalled, type PluginKind, type PluginListing,
} from '@/lib/api'
import { capabilityChips, fileSize, refusal } from '@/lib/daq-drivers'
import { helpHref, parseTarget } from '@/lib/help'

const KINDS: { kind: PluginKind; title: string; one: string }[] = [
  { kind: 'daq', title: 'Digitizer drivers', one: 'Digitizer driver' },
  { kind: 'current', title: 'Current modules', one: 'Current module' },
]

const GUIDE = parseTarget('hardware-plugins')

export function DriverSettings() {
  const { toast } = useToast()
  const [drivers, setDrivers] = useState<DaqDriver[] | null>(null)
  const [plugins, setPlugins] = useState<PluginListing | null>(null)
  const [refused, setRefused] = useState<string | null>(null)

  const [kind, setKind] = useState<PluginKind>('daq')
  const [file, setFile] = useState<File | null>(null)
  const [trusted, setTrusted] = useState(false)
  const [installing, setInstalling] = useState(false)
  const [said, setSaid] = useState<string | null>(null)
  // The server refused because a file of that name is there: offer to replace it.
  const [exists, setExists] = useState(false)
  const [installed, setInstalled] = useState<(PluginInstalled & { kind: PluginKind }) | null>(null)
  const input = useRef<HTMLInputElement>(null)

  const loadDrivers = useCallback(() => {
    getDaqDrivers().then((res) => setDrivers(res.drivers)).catch(() => setDrivers([]))
  }, [])

  useEffect(() => {
    loadDrivers()
    getPlugins().then(setPlugins)
      .catch((error) => setRefused(refusal(error, 'The plug-in files could not be listed.')))
  }, [loadDrivers])

  const choose = (chosen: File | null) => {
    setFile(chosen)
    setSaid(null)
    setExists(false)
    setInstalled(null)
  }

  const install = async (replace: boolean) => {
    if (!file || !trusted) return
    setInstalling(true)
    setSaid(null)
    try {
      const res = await installPlugin(kind, file, replace)
      setPlugins(res)
      setInstalled({ ...res.installed, kind })
      setExists(false)
      setFile(null)
      setTrusted(false)
      if (input.current) input.current.value = ''
      loadDrivers()
    } catch (error) {
      const message = refusal(error, 'The file could not be installed.')
      setSaid(message)
      setExists(/already a plug-in file/i.test(message))
    } finally {
      setInstalling(false)
    }
  }

  const remove = async (which: PluginKind, name: string) => {
    try {
      setPlugins(await removePlugin(which, name))
      loadDrivers()
      toast({ title: `${name} removed`, description: 'What it provided stays loaded until the DAQ server is restarted.' })
    } catch (error) {
      toast({ title: 'Could not remove the file', description: refusal(error, 'The server did not remove it.'), variant: 'destructive' })
    }
  }

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Installed drivers</CardTitle>
          <CardDescription>
            Built in, or added as a plug-in file.{' '}
            <Link href={helpHref(GUIDE.doc, GUIDE.anchor)} className="underline underline-offset-2">
              How to write one
            </Link>
          </CardDescription>
        </CardHeader>
        <CardContent>
          {drivers === null ? (
            <p className="text-sm text-muted-foreground">Loading…</p>
          ) : drivers.length === 0 ? (
            <p className="text-sm text-muted-foreground">The list of drivers could not be read.</p>
          ) : (
            <ul className="grid gap-3">
              {drivers.map((driver) => (
                <li key={driver.key} className="min-w-0 rounded-lg border p-3">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="break-words font-medium">{driver.label || driver.key}</span>
                    {driver.version && <span className="text-xs text-muted-foreground">driver {driver.version}</span>}
                    <Badge variant={driver.builtin ? 'secondary' : 'outline'} className="text-xs">
                      {driver.builtin ? 'built in' : 'added'}
                    </Badge>
                    {!driver.available && <Badge variant="destructive" className="text-xs">not loaded</Badge>}
                  </div>
                  {driver.description && driver.description !== driver.label && (
                    <p className="mt-0.5 break-words text-sm text-muted-foreground">{driver.description}</p>
                  )}
                  {!driver.builtin && driver.source && (
                    <p className="mt-0.5 break-all font-mono text-xs text-muted-foreground">{driver.source}</p>
                  )}
                  {driver.available ? (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {capabilityChips(driver.capabilities).map((chip) => (
                        <span key={chip} className="rounded-full border px-2 py-0.5 text-xs text-muted-foreground">{chip}</span>
                      ))}
                    </div>
                  ) : (
                    <p className="mt-1 break-words text-sm text-destructive" role="alert">
                      {driver.error ?? 'It could not be loaded.'}
                      {' '}
                      <span className="text-muted-foreground">
                        {driver.builtin
                          ? 'Boards of this kind cannot be used until the server can load it; the server log says why.'
                          : 'Install a corrected file below, then restart the DAQ server.'}
                      </span>
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Plug-in files</CardTitle>
          <CardDescription>For digitizers and beam-current instruments.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-6">
          {refused && <p className="text-sm text-destructive" role="alert">{refused}</p>}
          {!refused && !plugins && <p className="text-sm text-muted-foreground">Loading…</p>}
          {plugins && KINDS.map(({ kind: which, title }) => {
            const listing = plugins.kinds[which]
            if (!listing) return null
            return (
              <div key={which} className="min-w-0">
                <h3 className="text-sm font-semibold">{title}</h3>
                <p className="break-all font-mono text-xs text-muted-foreground">{listing.directory}</p>
                {listing.files.length === 0 ? (
                  <p className="mt-2 text-sm text-muted-foreground">No files.</p>
                ) : (
                  <ul className="mt-2 grid gap-2">
                    {listing.files.map((entry) => (
                      <li key={entry.name} className="flex min-w-0 flex-wrap items-start justify-between gap-2 rounded-lg border p-3">
                        <div className="min-w-0 flex-1 basis-56">
                          <p className="break-all font-mono text-sm font-medium">{entry.name}</p>
                          <p className="text-xs text-muted-foreground">
                            {[fileSize(entry.size),
                              entry.modified ? `changed ${new Date(entry.modified * 1000).toLocaleString()}` : null,
                            ].filter(Boolean).join(' · ')}
                          </p>
                          {entry.provides.length > 0 && (
                            <p className="mt-1 break-words text-sm">
                              Provides: {entry.provides.map((p) => p.label || p.key).join(', ')}
                            </p>
                          )}
                          {!entry.loaded && (
                            <p className="mt-1 text-sm text-warning">Not loaded yet: restart the DAQ server to use it.</p>
                          )}
                          {entry.loaded && entry.provides.length === 0 && entry.errors.length === 0 && (
                            <p className="mt-1 text-sm text-muted-foreground">It provides nothing.</p>
                          )}
                          {entry.errors.map((error, index) => (
                            <p key={index} className="mt-1 break-words text-sm text-destructive" role="alert">{error}</p>
                          ))}
                        </div>
                        <ConfirmAction
                          trigger={
                            <Button variant="ghost" size="sm" className="text-destructive hover:text-destructive">
                              <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                              Remove
                            </Button>
                          }
                          title={`Remove ${entry.name}?`}
                          description={
                            <p>
                              The file is deleted from this installation. What it provided stays loaded, and usable,
                              until the DAQ server is restarted; after that, boards or settings that need it stop
                              working until it is installed again.
                            </p>
                          }
                          confirmLabel={`Remove ${entry.name}`}
                          onConfirm={() => remove(which, entry.name)}
                        />
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )
          })}
          <div className="grid gap-4 border-t pt-4">
          <h3 className="text-sm font-semibold">Install a plug-in</h3>
          <div className="flex gap-2 rounded-md border border-warning/60 bg-warning/10 px-3 py-2 text-sm" role="note">
            <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
            <p className="min-w-0 break-words">
              {plugins?.warning
                ?? 'A plug-in is a program that runs inside the DAQ server with all its rights. Install only a file you wrote or trust.'}
            </p>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="plugin-kind">What it adds</Label>
              <Select value={kind} onValueChange={(v) => { setKind(v as PluginKind); setSaid(null); setExists(false) }}>
                <SelectTrigger id="plugin-kind"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {KINDS.map((k) => <SelectItem key={k.kind} value={k.kind}>{k.one}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="min-w-0 space-y-2">
              <Label htmlFor="plugin-file">File (.py)</Label>
              <Input id="plugin-file" ref={input} type="file" accept=".py,text/x-python"
                     onChange={(e) => choose(e.target.files?.[0] ?? null)} />
            </div>
          </div>

          <div className="flex items-start gap-2">
            <Checkbox id="plugin-trusted" className="mt-0.5" checked={trusted}
                      onCheckedChange={(on) => setTrusted(on === true)} />
            <Label htmlFor="plugin-trusted" className="leading-snug">I wrote this file or trust where it comes from</Label>
          </div>

          {said && <p className="break-words text-sm text-destructive" role="alert">{said}</p>}

          <div className="flex flex-wrap gap-2">
            <Button onClick={() => install(false)} disabled={!file || !trusted || installing || refused !== null}>
              <Upload className="mr-1.5 h-4 w-4" />
              {installing ? 'Installing…' : 'Install'}
            </Button>
            {exists && (
              <Button variant="outline" onClick={() => install(true)} disabled={!file || !trusted || installing}>
                Replace the existing file
              </Button>
            )}
          </div>

          {installed && (
            <div className="rounded-lg border bg-muted/30 p-3 text-sm" role="status">
              <p className="font-medium">
                <span className="break-all font-mono">{installed.name}</span> {installed.replaced ? 'was replaced.' : 'is installed.'}
              </p>
              {installed.provides.length > 0 && (
                <p className="mt-1 break-words">Provides: {installed.provides.map((p) => p.label || p.key).join(', ')}</p>
              )}
              {installed.errors.map((error, index) => (
                <p key={index} className="mt-1 break-words text-destructive" role="alert">{error}</p>
              ))}
              {installed.restart_needed ? (
                <p className="mt-1 font-medium text-warning">Restart the DAQ server to use the new version.</p>
              ) : installed.errors.length === 0 && installed.provides.length > 0 && (
                <p className="mt-1 text-muted-foreground">
                  {installed.kind === 'daq'
                    ? <>It can be used now: add a board on the <Link href="/board" className="underline underline-offset-2">Boards</Link> page.</>
                    : <>It can be used now: choose it under <Link href="/settings?view=current" className="underline underline-offset-2">Current module</Link>.</>}
                </p>
              )}
            </div>
          )}
          </div>
        </CardContent>
      </Card>
    </>
  )
}
