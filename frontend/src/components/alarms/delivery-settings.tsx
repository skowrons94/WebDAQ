'use client'

import { useCallback, useEffect, useState } from 'react'
import { CheckCircle, Loader2, Plug, Plus, Trash2, XCircle } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { useToast } from '@/components/ui/use-toast'
import { refreshAlertingHealth } from '@/hooks/use-alerting-health'
import {
  SEVERITIES, SEVERITY_LABELS, WEBHOOK_FORMAT_LABELS, parseAddresses, quietWords, webhookUrlProblem,
  type Severity,
} from '@/lib/alarm-rules'
import {
  getAlarmTransports, getDelivery, serverMessage, setEmailTransport, setRouting, setWebhookTransport,
  testEmail, testWebhook,
  type DeliveryInfo, type EmailSettings, type TestResult, type TransportRoute, type WebhookEndpoint,
  type WebhookSettings,
} from '@/lib/alarms-api'

/**
 * Settings → Notifications, the part added with alarms: e-mail, webhooks, and
 * which alarm goes where (severities, quiet hours, the limit per hour).
 *
 * Only an administrator of the experiment can change any of it; everyone else
 * sees how it is set, without the secrets and without the webhook addresses.
 */
export function DeliverySettings({ canEdit, onChanged }: { canEdit: boolean; onChanged?: () => void }) {
  const { toast } = useToast()
  const [email, setEmail] = useState<EmailSettings | null>(null)
  const [webhook, setWebhook] = useState<WebhookSettings | null>(null)
  const [delivery, setDelivery] = useState<DeliveryInfo | null>(null)
  const [busy, setBusy] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [transports, info] = await Promise.all([getAlarmTransports(), getDelivery()])
      setEmail(transports.email)
      setWebhook(transports.webhook)
      setDelivery(info)
    } catch {
      toast({ title: 'Error', description: 'The delivery settings could not be read', variant: 'destructive' })
    }
  }, [toast])

  useEffect(() => { void load() }, [load])

  async function act(key: string, work: () => Promise<unknown>, done?: string) {
    try {
      setBusy(key)
      await work()
      await load()
      void refreshAlertingHealth()
      onChanged?.()
      if (done) toast({ title: done })
    } catch (error) {
      toast({ title: 'Not saved', description: serverMessage(error, 'The change was not saved'),
              variant: 'destructive' })
    } finally {
      setBusy(null)
    }
  }

  if (!email || !webhook || !delivery) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center py-12">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </CardContent>
      </Card>
    )
  }

  return (
    <>
      <EmailCard settings={email} canEdit={canEdit} busy={busy !== null} act={act} />
      <WebhookCard settings={webhook} formats={delivery.webhook_formats} signatureHeader={delivery.signature_header}
                   canEdit={canEdit} busy={busy !== null} act={act} />
      <RoutingCard delivery={delivery} canEdit={canEdit} busy={busy !== null} act={act} />
    </>
  )
}

type Act = (key: string, work: () => Promise<unknown>, done?: string) => Promise<void>

function Result({ result }: { result?: TestResult | null }) {
  if (!result) return null
  return (
    <span className={`flex min-w-0 items-start gap-1.5 text-sm ${result.success ? 'text-success' : 'text-destructive'}`}>
      {result.success ? <CheckCircle className="mt-0.5 h-4 w-4 shrink-0" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0" />}
      <span className="break-words">{result.message}</span>
    </span>
  )
}

function ConfiguredBadge({ configured }: { configured: boolean }) {
  return configured
    ? <Badge variant="secondary" className="whitespace-nowrap">Configured</Badge>
    : <Badge variant="outline" className="whitespace-nowrap">Not configured</Badge>
}

// ── E-mail ───────────────────────────────────────────────────────────────────

function EmailCard({ settings, canEdit, busy, act }: {
  settings: EmailSettings; canEdit: boolean; busy: boolean; act: Act
}) {
  const [host, setHost] = useState(settings.host)
  const [port, setPort] = useState(String(settings.port))
  const [security, setSecurity] = useState(settings.security)
  const [verify, setVerify] = useState(settings.verify_certificate)
  const [username, setUsername] = useState(settings.username)
  const [password, setPassword] = useState('')
  const [sender, setSender] = useState(settings.sender)
  const [recipients, setRecipients] = useState<Record<Severity, string>>(() => ({
    info: settings.recipients.info.join(', '),
    warning: settings.recipients.warning.join(', '),
    critical: settings.recipients.critical.join(', '),
  }))
  const [testTo, setTestTo] = useState('')
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<TestResult | null>(null)

  const parsed = Object.fromEntries(SEVERITIES.map((s) => [s, parseAddresses(recipients[s])])) as
    Record<Severity, ReturnType<typeof parseAddresses>>
  const wrong = SEVERITIES.flatMap((s) => parsed[s].wrong)

  async function test() {
    setTesting(true)
    try {
      setResult(await testEmail(testTo.trim() || undefined))
    } catch (error) {
      setResult({ success: false, message: serverMessage(error, 'The DAQ server could not be reached.') })
    } finally {
      setTesting(false)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>E-mail</CardTitle>
        <CardDescription>
          Alarms by mail, through the mail server of your laboratory or provider. Who receives them is
          chosen per severity.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Switch id="email-enabled" checked={settings.enabled} disabled={!canEdit || !settings.configured || busy}
                  onCheckedChange={(checked) => act('email-enabled', () => setEmailTransport({ enabled: checked }))} />
          <Label htmlFor="email-enabled" className="min-w-0 flex-1">Send alarms by e-mail</Label>
          <ConfiguredBadge configured={settings.configured} />
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <Label htmlFor="email-host">Mail server</Label>
            <Input id="email-host" value={host} disabled={!canEdit} placeholder="smtp.example.org"
                   onChange={(e) => setHost(e.target.value)} />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-2">
              <Label htmlFor="email-security">Protection</Label>
              <Select value={security} disabled={!canEdit}
                      onValueChange={(value) => {
                        setSecurity(value as EmailSettings['security'])
                        setPort(value === 'ssl' ? '465' : value === 'none' ? '25' : '587')
                      }}>
                <SelectTrigger id="email-security"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="starttls">STARTTLS</SelectItem>
                  <SelectItem value="ssl">SSL/TLS</SelectItem>
                  <SelectItem value="none">None</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label htmlFor="email-port">Port</Label>
              <Input id="email-port" inputMode="numeric" value={port} disabled={!canEdit}
                     onChange={(e) => setPort(e.target.value)} />
            </div>
          </div>
          <div className="space-y-2">
            <Label htmlFor="email-user">User name (if the server asks)</Label>
            <Input id="email-user" value={username} disabled={!canEdit} autoComplete="off"
                   onChange={(e) => setUsername(e.target.value)} />
          </div>
          <div className="space-y-2">
            <Label htmlFor="email-password">Password</Label>
            <Input id="email-password" type="password" value={password} disabled={!canEdit} autoComplete="new-password"
                   placeholder={settings.password ? 'Unchanged' : 'Not set'}
                   onChange={(e) => setPassword(e.target.value)} />
          </div>
          <div className="space-y-2 sm:col-span-2">
            <Label htmlFor="email-sender">Sender address</Label>
            <Input id="email-sender" type="email" value={sender} disabled={!canEdit} placeholder="daq@example.org"
                   onChange={(e) => setSender(e.target.value)} />
          </div>
        </div>
        {security === 'none' && (
          <p className="rounded-md border border-warning/60 bg-warning/5 p-3 text-sm">
            Without protection the mails, and the password if one is set, cross the network readable.
            Use this only for a mail relay inside your own network.
          </p>
        )}
        {security !== 'none' && (
          <label className="flex items-center gap-2 text-sm">
            <Checkbox checked={verify} disabled={!canEdit} onCheckedChange={(checked) => setVerify(checked === true)} />
            Check the server&apos;s certificate (switch off only for a server with a certificate of its own)
          </label>
        )}

        <fieldset className="space-y-3 border-t pt-4">
          <legend className="text-sm font-medium">Recipients</legend>
          <p className="text-xs text-muted-foreground">
            Addresses separated by commas. A severity with no address is not mailed.
          </p>
          {[...SEVERITIES].reverse().map((severity) => (
            <div key={severity} className="space-y-1.5">
              <Label htmlFor={`email-to-${severity}`} className="text-xs">{SEVERITY_LABELS[severity]} alarms</Label>
              <Input id={`email-to-${severity}`} value={recipients[severity]} disabled={!canEdit}
                     placeholder="shift@example.org, someone@example.org"
                     onChange={(e) => setRecipients((r) => ({ ...r, [severity]: e.target.value }))} />
            </div>
          ))}
          {wrong.length > 0 && (
            <p className="text-xs text-destructive">Not an e-mail address: {wrong.join(', ')}</p>
          )}
        </fieldset>

        {canEdit && (
          <div className="flex flex-wrap items-center gap-3 border-t pt-4">
            <Button disabled={busy || wrong.length > 0}
                    onClick={() => act('email-save', () => setEmailTransport({
                      host, port: port.trim() === '' ? undefined : Number(port), security,
                      verify_certificate: verify, username, password, sender,
                      recipients: Object.fromEntries(SEVERITIES.map((s) => [s, parsed[s].addresses])),
                    }).then(() => setPassword('')), 'E-mail settings saved')}>
              Save
            </Button>
            <Input aria-label="Send the test to" className="w-full sm:w-56" value={testTo} type="email"
                   placeholder="Test to (empty: everyone)" onChange={(e) => setTestTo(e.target.value)} />
            <Button variant="outline" disabled={busy || testing || !settings.host || !settings.sender} onClick={test}>
              {testing ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plug className="mr-1.5 h-4 w-4" />}
              Send a test
            </Button>
            <Result result={result} />
          </div>
        )}
      </CardContent>
    </Card>
  )
}

// ── Webhooks ─────────────────────────────────────────────────────────────────

const NEW_ENDPOINT: WebhookEndpoint = {
  name: '', url: '', format: 'slack', enabled: true, secret_mode: 'none', header_name: 'Authorization',
  severities: [...SEVERITIES],
}

const FORMAT_HINTS: Record<string, string> = {
  json: 'Every field of the alarm as JSON, for a script or a service of your own.',
  slack: 'The "incoming webhook" address from Slack; also understood by Rocket.Chat and many others.',
  mattermost: 'The "incoming webhook" address from Mattermost.',
  teams: 'The address of an "Incoming Webhook" connector or workflow of a Teams channel.',
  ntfy: 'The address of an ntfy topic, e.g. https://ntfy.example.org/daq-alarms.',
}

function WebhookCard({ settings, formats, signatureHeader, canEdit, busy, act }: {
  settings: WebhookSettings; formats: string[]; signatureHeader: string; canEdit: boolean; busy: boolean; act: Act
}) {
  const [endpoints, setEndpoints] = useState<WebhookEndpoint[]>(settings.endpoints)
  const [results, setResults] = useState<Record<string, TestResult | null>>({})
  const [testing, setTesting] = useState<string | null>(null)
  // What the server holds, again, after a save.
  useEffect(() => { setEndpoints(settings.endpoints) }, [settings.endpoints])

  const change = (index: number, changes: Partial<WebhookEndpoint>) =>
    setEndpoints((list) => list.map((e, i) => (i === index ? { ...e, ...changes } : e)))
  const problems = endpoints.map((e) => (e.url_hidden ? null : webhookUrlProblem(e.url)))
  const dirty = JSON.stringify(endpoints) !== JSON.stringify(settings.endpoints)

  async function test(id: string) {
    setTesting(id)
    try {
      const result = await testWebhook(id)
      setResults((r) => ({ ...r, [id]: result }))
    } catch (error) {
      setResults((r) => ({ ...r, [id]: { success: false, message: serverMessage(error, 'The DAQ server could not be reached.') } }))
    } finally {
      setTesting(null)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Webhooks</CardTitle>
        <CardDescription>
          Alarms posted to a web address: a channel in Slack, Mattermost or Microsoft Teams, an ntfy
          topic for phones, or a program of your own. Only http and https addresses are used.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Switch id="webhook-enabled" checked={settings.enabled} disabled={!canEdit || !settings.configured || busy}
                  onCheckedChange={(checked) => act('webhook-enabled', () => setWebhookTransport({ enabled: checked }))} />
          <Label htmlFor="webhook-enabled" className="min-w-0 flex-1">Post alarms to the webhooks</Label>
          <ConfiguredBadge configured={settings.configured} />
        </div>

        {endpoints.length === 0 && (
          <p className="rounded-md border border-dashed p-4 text-sm text-muted-foreground">No webhook yet.</p>
        )}

        {endpoints.map((endpoint, index) => (
          <div key={endpoint.id ?? `new-${index}`} className="space-y-3 rounded-lg border p-3 sm:p-4">
            <div className="flex items-start justify-between gap-3">
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-3">
                <Switch aria-label={`Webhook ${endpoint.name || index + 1} on`} checked={endpoint.enabled}
                        disabled={!canEdit} onCheckedChange={(checked) => change(index, { enabled: checked })} />
                <Input aria-label="Name of the webhook" className="min-w-0 flex-1 basis-40" value={endpoint.name}
                       disabled={!canEdit} maxLength={60} placeholder="Name, e.g. Control room channel"
                       onChange={(e) => change(index, { name: e.target.value })} />
              </div>
              {canEdit && (
                <Button variant="ghost" size="icon" className="shrink-0 text-destructive"
                        aria-label={`Remove the webhook ${endpoint.name || index + 1}`} title="Remove (saved with Save)"
                        onClick={() => setEndpoints((list) => list.filter((_, i) => i !== index))}>
                  <Trash2 className="h-4 w-4" />
                </Button>
              )}
            </div>
            <div className="grid gap-3 sm:grid-cols-3">
              <div className="space-y-1.5">
                <Label className="text-xs" htmlFor={`wh-format-${index}`}>Format</Label>
                <Select value={endpoint.format} disabled={!canEdit}
                        onValueChange={(value) => change(index, { format: value })}>
                  <SelectTrigger id={`wh-format-${index}`}><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {formats.map((format) => (
                      <SelectItem key={format} value={format}>{WEBHOOK_FORMAT_LABELS[format] ?? format}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1.5 sm:col-span-2">
                <Label className="text-xs" htmlFor={`wh-url-${index}`}>Address</Label>
                <Input id={`wh-url-${index}`} value={endpoint.url} disabled={!canEdit || endpoint.url_hidden}
                       placeholder="https://…" autoComplete="off"
                       onChange={(e) => change(index, { url: e.target.value })} />
                <p className="text-xs text-muted-foreground">
                  {endpoint.url_hidden ? 'The full address is shown to administrators of the experiment only.'
                    : FORMAT_HINTS[endpoint.format]}
                </p>
                {canEdit && endpoint.url !== '' && problems[index] && (
                  <p className="text-xs text-destructive">{problems[index]}</p>
                )}
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs" htmlFor={`wh-secret-mode-${index}`}>Secret</Label>
                <Select value={endpoint.secret_mode} disabled={!canEdit}
                        onValueChange={(value) => change(index, { secret_mode: value as WebhookEndpoint['secret_mode'] })}>
                  <SelectTrigger id={`wh-secret-mode-${index}`}><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">No secret</SelectItem>
                    <SelectItem value="header">Sent in a header</SelectItem>
                    <SelectItem value="hmac">Signs the message (HMAC)</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              {endpoint.secret_mode === 'header' && (
                <div className="space-y-1.5">
                  <Label className="text-xs" htmlFor={`wh-header-${index}`}>Header</Label>
                  <Input id={`wh-header-${index}`} value={endpoint.header_name} disabled={!canEdit}
                         onChange={(e) => change(index, { header_name: e.target.value })} />
                </div>
              )}
              {endpoint.secret_mode !== 'none' && (
                <div className="space-y-1.5">
                  <Label className="text-xs" htmlFor={`wh-secret-${index}`}>
                    {endpoint.secret_mode === 'header' ? 'Value of the header' : 'Shared secret'}
                  </Label>
                  <Input id={`wh-secret-${index}`} type="password" value={endpoint.secret ?? ''} disabled={!canEdit}
                         autoComplete="new-password"
                         placeholder={endpoint.secret_set ? 'Unchanged' : endpoint.secret_mode === 'header' ? 'Bearer …' : 'Not set'}
                         onChange={(e) => change(index, { secret: e.target.value })} />
                </div>
              )}
            </div>
            {endpoint.secret_mode === 'hmac' && (
              <p className="text-xs text-muted-foreground">
                Each message carries the header {signatureHeader}: sha256=&lt;HMAC-SHA256 of the body under
                the shared secret&gt;, which the receiving program can check.
              </p>
            )}
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t pt-3">
              <span className="text-xs text-muted-foreground">Gets</span>
              {SEVERITIES.map((severity) => (
                <label key={severity} className="flex items-center gap-2 text-sm">
                  <Checkbox checked={endpoint.severities.includes(severity)} disabled={!canEdit}
                            onCheckedChange={(checked) => change(index, {
                              severities: SEVERITIES.filter((s) => (s === severity ? checked === true
                                : endpoint.severities.includes(s))),
                            })} />
                  {SEVERITY_LABELS[severity]}
                </label>
              ))}
              {canEdit && endpoint.id && (
                <Button size="sm" variant="outline" className="ml-auto" disabled={busy || testing !== null || dirty}
                        title={dirty ? 'Save first: the test uses what is saved' : undefined}
                        onClick={() => test(endpoint.id!)}>
                  {testing === endpoint.id ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plug className="mr-1.5 h-4 w-4" />}
                  Send a test
                </Button>
              )}
            </div>
            {endpoint.id && <Result result={results[endpoint.id]} />}
          </div>
        ))}

        {canEdit && (
          <div className="flex flex-wrap items-center gap-3 border-t pt-4">
            <Button disabled={busy || !dirty || problems.some((p) => p !== null)}
                    onClick={() => act('webhook-save', () => setWebhookTransport({ endpoints }), 'Webhooks saved')}>
              Save
            </Button>
            <Button variant="outline" disabled={busy || endpoints.length >= 8}
                    onClick={() => setEndpoints((list) => [...list, { ...NEW_ENDPOINT }])}>
              <Plus className="mr-1.5 h-4 w-4" />
              Add a webhook
            </Button>
            {dirty && <span className="text-xs text-muted-foreground">Not saved yet.</span>}
          </div>
        )}
      </CardContent>
    </Card>
  )
}

// ── Routing ──────────────────────────────────────────────────────────────────

const OFF = ' off'

function RoutingCard({ delivery, canEdit, busy, act }: {
  delivery: DeliveryInfo; canEdit: boolean; busy: boolean; act: Act
}) {
  const names = Object.keys(delivery.routing.transports)
  const save = (name: string, changes: Partial<TransportRoute>) =>
    act(`route-${name}`, () => setRouting({ transports: { [name]: changes } }))

  function routeBlock(name: string) {
    const route = delivery.routing.transports[name]
    const ready = delivery.ready[name]
    return (
            <div key={name} className="space-y-3 rounded-lg border p-3 sm:p-4">
              <div className="flex flex-wrap items-center gap-2">
                <p className="font-medium">{delivery.labels[name] ?? name}</p>
                {!ready && <Badge variant="outline" className="whitespace-nowrap">Off or not set up</Badge>}
                {delivery.health[name]?.failing && (
                  <Badge className="whitespace-nowrap bg-warning/10 text-warning">Failing</Badge>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
                <span className="text-xs text-muted-foreground">Takes</span>
                {SEVERITIES.map((severity) => (
                  <label key={severity} className="flex items-center gap-2 text-sm">
                    <Checkbox checked={route.severities.includes(severity)} disabled={!canEdit || busy}
                              onCheckedChange={(checked) => save(name, {
                                severities: SEVERITIES.filter((s) => (s === severity ? checked === true
                                  : route.severities.includes(s))),
                              })} />
                    {SEVERITY_LABELS[severity]}
                  </label>
                ))}
              </div>
              <div className="flex flex-wrap items-end gap-x-4 gap-y-3">
                <label className="flex items-center gap-2 text-sm">
                  <Switch checked={route.quiet.enabled} disabled={!canEdit || busy}
                          aria-label={`Quiet hours for ${delivery.labels[name] ?? name}`}
                          onCheckedChange={(checked) => save(name, { quiet: { ...route.quiet, enabled: checked } })} />
                  Quiet hours
                </label>
                {route.quiet.enabled && (
                  <>
                    <div className="space-y-1">
                      <Label className="text-xs" htmlFor={`quiet-start-${name}`}>From</Label>
                      <Input id={`quiet-start-${name}`} type="time" className="w-32" defaultValue={route.quiet.start}
                             disabled={!canEdit || busy}
                             onBlur={(e) => e.target.value && e.target.value !== route.quiet.start
                               && save(name, { quiet: { ...route.quiet, start: e.target.value } })} />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-xs" htmlFor={`quiet-end-${name}`}>To</Label>
                      <Input id={`quiet-end-${name}`} type="time" className="w-32" defaultValue={route.quiet.end}
                             disabled={!canEdit || busy}
                             onBlur={(e) => e.target.value && e.target.value !== route.quiet.end
                               && save(name, { quiet: { ...route.quiet, end: e.target.value } })} />
                    </div>
                    <label className="flex items-center gap-2 pb-2 text-sm">
                      <Checkbox checked={route.quiet.except_critical} disabled={!canEdit || busy}
                                onCheckedChange={(checked) => save(name, {
                                  quiet: { ...route.quiet, except_critical: checked === true } })} />
                      Critical alarms still get through
                    </label>
                  </>
                )}
                <div className="space-y-1 sm:ml-auto">
                  <Label className="text-xs" htmlFor={`max-${name}`}>Most messages per hour</Label>
                  <NumericInput id={`max-${name}`} className="w-28" min={1} max={1000} step={1}
                                value={route.max_per_hour} disabled={!canEdit || busy}
                                onValueChange={() => undefined}
                                onBlur={(e) => {
                                  const value = Math.round(Number(e.target.value))
                                  if (value >= 1 && value <= 1000 && value !== route.max_per_hour) {
                                    void save(name, { max_per_hour: value })
                                  }
                                }} />
                </div>
              </div>
              {route.quiet.enabled && (
                <p className="text-xs text-muted-foreground">
                  {quietWords(route.quiet)}, by the clock of the DAQ computer.
                </p>
              )}
            </div>
          )
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Which alarm goes where</CardTitle>
        <CardDescription>
          Per destination: the severities it takes, its quiet hours, and how many messages an hour
          it sends before the rest are summed up in one line.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {[...names.filter((name) => delivery.ready[name]), ...(names.some((name) => !delivery.ready[name]) ? [OFF] : [])].map((name) => {
          // The destinations that are off fold into one line: their routes
          // matter once they are switched on.
          if (name === OFF) {
            const off = names.filter((n) => !delivery.ready[n])
            return (
              <details key={OFF} className="text-sm">
                <summary className="cursor-pointer text-muted-foreground">
                  Off or not set up: {off.map((n) => delivery.labels[n] ?? n).join(', ')}
                </summary>
                <div className="mt-3 space-y-4">{off.map((n) => routeBlock(n))}</div>
              </details>
            )
          }
          return routeBlock(name)
        })}
        <div className="flex items-start gap-3 border-t pt-4">
          <Switch id="alarm-logbook" checked={delivery.routing.logbook} disabled={!canEdit || busy}
                  onCheckedChange={(checked) => act('logbook', () => setRouting({ logbook: checked }))} />
          <div className="min-w-0">
            <Label htmlFor="alarm-logbook">Write alarms into the logbook</Label>
            <p className="text-xs text-muted-foreground">
              One entry per warning or critical alarm, with when it started, who acknowledged it and
              when it cleared.
            </p>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}
