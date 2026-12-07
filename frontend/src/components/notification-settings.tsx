'use client'

import { requestError } from '@/lib/request-error'
import { StatusBadge } from '@/components/ui/status-badge'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useEffect, useState } from 'react'
import {
  Bell, CheckCircle, Loader2, Pencil, Plug, Plus, Trash2, XCircle,
} from 'lucide-react'

import { DeliverySettings } from '@/components/alarms/delivery-settings'
import { DestinationCard } from '@/components/alarms/destination-card'
import { RuleBuilder } from '@/components/alarms/rule-builder'
import { SeverityBadge } from '@/components/alarms/severity-badge'
import { useAccount } from '@/hooks/use-account'
import { refreshAlarms } from '@/hooks/use-alarms'
import {
  SEVERITIES, SEVERITY_LABELS, describeRule, durationWords,
  type BuilderRule, type RuleOptions, type Severity,
} from '@/lib/alarm-rules'
import { getDelivery, getRuleOptions, serverMessage, type DeliveryInfo } from '@/lib/alarms-api'
import { nameCurrentMonitors, routedNote, transportState } from '@/lib/alarm-rules'
import { getCurrentMonitors } from '@/lib/api'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import {
  Card, CardContent, CardDescription, CardHeader, CardTitle,
} from '@/components/ui/card'
import { useToast } from '@/components/ui/use-toast'
import { refreshAlertingHealth } from '@/hooks/use-alerting-health'
import {
  addAlertRule, deleteAlertRule, getAlertRules, getNotificationTransports,
  setAlertWatcher, setNotificationSettings, setTelegramTransport, setZulipTransport,
  testNotificationTransport, updateAlertRule,
  type AlertRule, type AlertRuleType, type AlertStatus, type TransportSettings,
} from '@/lib/api'

/**
 * Settings → Notifications.
 *
 * Two halves: where messages can go (Telegram, Zulip, e-mail, webhooks, and
 * which severity goes to which) and what is worth sending one (the alert
 * rules). A rule names its own destinations, so a board failure can wake the
 * whole shift on Zulip while a beam-current dip only goes to the Telegram
 * group.
 *
 * Everyone sees this page; only an administrator of the experiment changes it
 * (the transports hold credentials, and a rule can stop a run).
 */

const TRANSPORT_NAMES: Record<string, string> = {
  telegram: 'Telegram', zulip: 'Zulip', email: 'E-mail', webhook: 'Webhook',
}
const REPEATS = [0, 300, 600, 1800, 3600, 4 * 3600]

type TestResult = { success: boolean; message: string }

const COMPARISONS = [
  { value: 'below', label: 'below' },
  { value: 'above', label: 'above' },
]

export function NotificationSettings() {
  const { toast } = useToast()

  const [telegram, setTelegram] = useState<TransportSettings | null>(null)
  const [zulip, setZulip] = useState<TransportSettings | null>(null)
  const [rules, setRules] = useState<AlertRule[]>([])
  const [types, setTypes] = useState<AlertRuleType[]>([])
  const [status, setStatus] = useState<AlertStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [testResult, setTestResult] = useState<Record<string, TestResult | null>>({})

  // Telegram fields
  const [botToken, setBotToken] = useState('')
  const [chatId, setChatId] = useState('')
  // Zulip fields
  const [site, setSite] = useState('')
  const [botEmail, setBotEmail] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [stream, setStream] = useState('')
  const [topic, setTopic] = useState('')

  const [newRuleType, setNewRuleType] = useState<AlertRule['type']>('board_failure')
  const { isExperimentAdmin: canEdit, role } = useAccount()
  const [options, setOptions] = useState<RuleOptions | null>(null)
  // Whether each destination is on and delivering, for the line at the top.
  const [delivery, setDelivery] = useState<DeliveryInfo | null>(null)
  const [builderOpen, setBuilderOpen] = useState(false)
  const [editing, setEditing] = useState<BuilderRule | null>(null)
  // Everything is locked while a change is being saved, and for who may only look.
  const locked = busy !== null || !canEdit

  useEffect(() => { refresh(true) }, [])
  // Opened from an "Alerts are off" link (…#alerts): the card is only there
  // once the status has loaded, so the browser's own jump to it found nothing.
  const loaded = status !== null
  useEffect(() => {
    if (!loaded || typeof window === 'undefined' || window.location.hash !== '#alerts') return
    document.getElementById('alerts')?.scrollIntoView({ block: 'start' })
  }, [loaded])

  // `saved`: the form just saved. Only its fields are taken from the server
  // again; what is typed in the other forms is kept (a save elsewhere must not
  // wipe a half-typed Zulip address).
  async function refresh(initial = false, saved: 'telegram' | 'zulip' | null = null) {
    try {
      if (initial) setLoading(true)
      const [transports, ruleData, ruleOptions] = await Promise.all([
        getNotificationTransports(), getAlertRules(), getRuleOptions(),
      ])
      setOptions(ruleOptions)
      getDelivery().then(setDelivery).catch(() => setDelivery(null))
      // The rules name their current monitor; one removed since says so.
      getCurrentMonitors().then((r) => { nameCurrentMonitors(r.monitors); setRules((x) => [...x]) }).catch(() => {})
      setTelegram(transports.telegram)
      setZulip(transports.zulip)
      // Secrets arrive masked; leave the inputs empty so saving keeps them.
      if (initial || saved === 'telegram') {
        setChatId(transports.telegram.chat_id ?? '')
        setBotToken('')
      }
      if (initial || saved === 'zulip') {
        setSite(transports.zulip.site ?? '')
        setBotEmail(transports.zulip.bot_email ?? '')
        setStream(transports.zulip.stream ?? '')
        setTopic(transports.zulip.topic ?? '')
        setApiKey('')
      }
      setRules(ruleData.rules)
      setTypes(ruleData.types)
      setStatus(ruleData.status)
    } catch (error) {
      console.error('Failed to load notification settings:', error)
      const answered = (error as { response?: { status?: number } })?.response?.status
      toast({ title: 'Could not load the notification settings',
              description: answered ? serverMessage(error, `The DAQ server gave error ${answered}. See Troubleshoot.`)
                : 'The DAQ server did not answer.',
              variant: 'destructive' })
    } finally {
      setLoading(false)
    }
  }

  async function act(key: string, work: () => Promise<unknown>, success?: string) {
    try {
      setBusy(key)
      const result = await work()
      await refresh(false, key === 'telegram-save' ? 'telegram' : key === 'zulip-save' ? 'zulip' : null)
      const routed = routedNote(result)
      if (routed) toast({ title: 'Alert rules routed', description: routed })
      // The bell and the overview say when alerting is off: let them know now.
      void refreshAlertingHealth()
      void refreshAlarms()
      if (success) toast({ title: success })
    } catch (error: unknown) {
      toast({ title: 'Not saved', description: requestError(error), variant: 'destructive' })
    } finally {
      setBusy(null)
    }
  }

  async function test(transport: 'telegram' | 'zulip') {
    try {
      setBusy(`test-${transport}`)
      const result = await testNotificationTransport(transport)
      setTestResult((r) => ({ ...r, [transport]: result }))
    } catch (error) {
      setTestResult((r) => ({
        ...r,
        [transport]: { success: false, message: requestError(error) },
      }))
    } finally {
      setBusy(null)
    }
  }

  function ruleStatus(id: string) {
    return status?.rules.find((r) => r.id === id)
  }

  if (loading) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center py-16">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </CardContent>
      </Card>
    )
  }

  const ready = status?.transports_ready ?? {}
  const readyTransports = Object.keys(TRANSPORT_NAMES).filter((name) => ready[name])

  return (
    <div className="space-y-6">
      {/* The destinations that are on, and whether they deliver, before any
          form: the question is first whether an alert reaches anybody. */}
      {delivery && (() => {
        const on = Object.keys(delivery.labels).filter((name) => delivery.ready[name])
        return (
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-sm" data-testid="destinations-summary">
            <span className="font-medium">Sending to</span>
            {on.length === 0
              ? <StatusBadge state="warning" label="No destination on" />
              : on.map((name) => {
                  const failing = transportState(delivery.health[name], true) === 'failing'
                  return <StatusBadge key={name} state={failing ? 'error' : 'ready'}
                                      label={`${delivery.labels[name] ?? name}${failing ? ': failing' : ''}`}
                                      title={failing ? delivery.health[name]?.last_error : undefined} />
                })}
          </p>
        )
      })()}
      {role !== undefined && !canEdit && (
        <p className="text-sm text-muted-foreground">Acknowledge and mute alarms on the Alerts page.</p>
      )}
      {/* ── Where messages go ─────────────────────────────────────────────── */}
      <DestinationCard title="Telegram" configured={!!telegram?.configured} enabled={!!telegram?.enabled} canEdit={canEdit}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <Switch
              id="telegram-enabled"
              checked={telegram?.enabled ?? false}
              disabled={!telegram?.configured || locked}
              onCheckedChange={(checked) => act('telegram-enabled',
                () => setTelegramTransport({ enabled: checked }))}
            />
            {/* Tapping the words toggles the switch too. */}
            <Label htmlFor="telegram-enabled" className="min-w-0 flex-1">Send to Telegram</Label>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="tg-token">Bot token</Label>
              <Input id="tg-token" type="password" value={botToken}
                     onChange={(e) => setBotToken(e.target.value)}
                     placeholder={telegram?.bot_token ? 'Unchanged' : 'Not set'} />
            </div>
            <div className="space-y-2">
              <Label htmlFor="tg-chat">Chat ID</Label>
              <Input id="tg-chat" value={chatId} onChange={(e) => setChatId(e.target.value)}
                     placeholder="-1001234567890" aria-describedby="tg-chat-hint" />
              <p id="tg-chat-hint" className="text-xs text-muted-foreground">
                Of the group the bot is in.
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button disabled={locked}
                    onClick={() => act('telegram-save',
                      () => setTelegramTransport({ bot_token: botToken, chat_id: chatId }),
                      'Telegram settings saved')}>
              Save
            </Button>
            <Button variant="outline" disabled={locked || !telegram?.configured}
                    onClick={() => test('telegram')}>
              {busy === 'test-telegram'
                ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
                : <Plug className="mr-1.5 h-4 w-4" />}
              Test message
            </Button>
            <Result result={testResult.telegram} />
          </div>
      </DestinationCard>

      <DestinationCard title="Zulip" configured={!!zulip?.configured} enabled={!!zulip?.enabled} canEdit={canEdit}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <Switch
              id="zulip-enabled"
              checked={zulip?.enabled ?? false}
              disabled={!zulip?.configured || locked}
              onCheckedChange={(checked) => act('zulip-enabled',
                () => setZulipTransport({ enabled: checked }))}
            />
            {/* Tapping the words toggles the switch too. */}
            <Label htmlFor="zulip-enabled" className="min-w-0 flex-1">Send to Zulip</Label>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="zulip-site">Organisation URL</Label>
              <Input id="zulip-site" value={site} onChange={(e) => setSite(e.target.value)}
                     placeholder="https://chat.example.org" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="zulip-email">Bot email</Label>
              <Input id="zulip-email" value={botEmail}
                     onChange={(e) => setBotEmail(e.target.value)}
                     placeholder="webdaq-bot@chat.example.org" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="zulip-key">Bot API key</Label>
              <Input id="zulip-key" type="password" value={apiKey}
                     onChange={(e) => setApiKey(e.target.value)}
                     placeholder={zulip?.api_key ? 'Unchanged' : 'Not set'} />
            </div>
            <div className="space-y-2">
              <Label htmlFor="zulip-stream">Stream</Label>
              <Input id="zulip-stream" value={stream}
                     onChange={(e) => setStream(e.target.value)} placeholder="DAQ" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="zulip-topic">Topic</Label>
              <Input id="zulip-topic" value={topic} onChange={(e) => setTopic(e.target.value)}
                     placeholder="DAQ alerts" />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button disabled={locked}
                    onClick={() => act('zulip-save', () => setZulipTransport({
                      site, bot_email: botEmail, api_key: apiKey, stream, topic,
                    }), 'Zulip settings saved')}>
              Save
            </Button>
            <Button variant="outline" disabled={locked || !zulip?.configured}
                    onClick={() => test('zulip')}>
              {busy === 'test-zulip'
                ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
                : <Plug className="mr-1.5 h-4 w-4" />}
              Test message
            </Button>
            <Result result={testResult.zulip} />
          </div>
      </DestinationCard>

      <DeliverySettings canEdit={canEdit} onChanged={() => { void refresh() }} />

      {/* ── What is worth a message ───────────────────────────────────────── */}
      {/* id: the "Alerts are off" links land here, on the watcher control. */}
      <Card id="alerts" className="scroll-mt-20">
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <Bell className="h-4 w-4" />
              Alert rules
            </CardTitle>
            <div className="flex items-center gap-2">
              {/* Amber, as on the Alerts page: a stopped watcher needs attention, it
                  is not an error of the run. */}
              <StatusBadge state={status?.watching ? 'running' : 'warning'}
                           label={status?.watching ? 'Watching' : 'Not watching'} />
              {!status?.watching && (
                <Button size="sm" variant="outline" disabled={locked}
                        onClick={() => act('watcher', () => setAlertWatcher('start'),
                                          'Watching for alerts')}>
                  Start watching
                </Button>
              )}
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex items-center gap-3">
            <Switch id="notify-recovery" checked={status?.notify_recovery ?? true} disabled={locked}
                    onCheckedChange={(checked) => act('recovery',
                      () => setNotificationSettings({ notify_recovery: checked }))} />
            <Label htmlFor="notify-recovery">Also send when a condition clears</Label>
          </div>

          {status?.load_error && (
            <p className="rounded-md border border-destructive/50 bg-destructive/5 p-3 text-sm">
              {status.load_error}
            </p>
          )}

          {(status?.rejected_rules?.length ?? 0) > 0 && (
            <div className="rounded-md border border-warning/60 bg-warning/5 p-3 text-sm">
              <p className="font-medium">
                {status!.rejected_rules!.length} saved alert
                {status!.rejected_rules!.length === 1 ? '' : 's'} unreadable, not watched
              </p>
              <ul className="mt-1 list-inside list-disc text-xs text-muted-foreground">
                {status!.rejected_rules!.map((rejected, i) => (
                  <li key={i}>{ruleLabel(rejected.rule)}: {rejected.reason}</li>
                ))}
              </ul>
              <p className="mt-1 text-xs text-muted-foreground">
                Fix them in conf/alerts.json, or add them again here.
              </p>
            </div>
          )}

          {!status?.watching && (
            <p className="rounded-md border border-destructive/50 bg-destructive/5 p-3 text-sm">
              No alert can be raised. Press <span className="font-medium">Start watching</span>.
            </p>
          )}

          {rules.length === 0 && (
            <p className="rounded-md border border-dashed p-4 text-sm text-muted-foreground">
              No alerts yet. Nothing will be sent.
            </p>
          )}

          <div className="space-y-3">
            {rules.map((rule) => (
              <RuleCard key={rule.id} rule={rule} busy={locked} options={options}
                        typeName={types.find((t) => t.type === rule.type)?.name}
                        onEdit={() => { setEditing(rule as unknown as BuilderRule); setBuilderOpen(true) }}
                        alerting={ruleStatus(rule.id)?.alerting ?? false}
                        notReady={ruleStatus(rule.id)?.transports_not_ready ?? []}
                        unmeasured={ruleStatus(rule.id)?.unmeasured ?? false}
                        unmeasuredFor={ruleStatus(rule.id)?.unmeasured_for ?? null}
                        onChange={(changes) => act(`rule-${rule.id}`,
                          () => updateAlertRule(rule.id, changes))}
                        onDelete={() => act(`delete-${rule.id}`,
                          () => deleteAlertRule(rule.id), 'Alert removed')} />
            ))}
          </div>

          {canEdit && (
            <div className="flex flex-wrap items-center gap-2 border-t pt-4">
                <Button disabled={locked || !options}
                        onClick={() => { setEditing(null); setBuilderOpen(true) }}>
                  <Plus className="mr-1.5 h-4 w-4" />
                  New rule
                </Button>
                <Select value={newRuleType}
                        onValueChange={(value) => setNewRuleType(value as AlertRule['type'])}>
                  <SelectTrigger className="w-full sm:w-56" aria-label="Built-in alert type"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {types.filter((type) => type.type !== 'measurement').map((type) => (
                      <SelectItem key={type.type} value={type.type}>{type.name}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Button variant="outline" disabled={locked}
                        onClick={() => act('add', () => addAlertRule({
                          type: newRuleType, transports: readyTransports.length ? readyTransports : ['telegram'],
                          params: newRuleType === 'graphite_metric'
                            ? { metric: 'ancillary.rates.bo_0.writeRate' } : {},
                        }), 'Alert added')}>
                  <Plus className="mr-1.5 h-4 w-4" />
                  Add built-in alert
                </Button>
            </div>
          )}
        </CardContent>
      </Card>

      {options && (
        <RuleBuilder open={builderOpen} onOpenChange={setBuilderOpen} options={options} rule={editing}
                     defaultTransports={readyTransports}
                     onSave={async (rule) => {
                       if (rule.id) await updateAlertRule(rule.id, rule as unknown as Partial<AlertRule>)
                       else await addAlertRule(rule as unknown as Partial<AlertRule>)
                       await refresh()
                       void refreshAlertingHealth()
                       void refreshAlarms()
                       toast({ title: rule.id ? 'Rule saved' : 'Rule added' })
                     }} />
      )}
    </div>
  )
}

/**
 * A number the server owns: shows the stored value, lets it be typed, and never
 * writes an empty box as 0 — a threshold of zero is an alert that never fires or
 * never stops.
 */
function NumberField({ value, draft, setDraft, field, onCommit, min, step, label }: {
  value: number
  draft: string | undefined
  setDraft: React.Dispatch<React.SetStateAction<Record<string, string | undefined>>>
  field: string
  onCommit: (value: number) => void
  min?: number
  step?: string
  /** The field's visible label, as its accessible name. */
  label?: string
}) {
  return (
    <Input
      aria-label={label}
      type="number"
      min={min}
      step={step}
      value={draft ?? String(value)}
      onChange={(e) => setDraft((d) => ({ ...d, [field]: e.target.value }))}
      onBlur={(e) => {
        const text = e.target.value.trim()
        setDraft((d) => ({ ...d, [field]: undefined }))
        const parsed = Number(text)
        // An empty or unreadable box means "leave it alone", not zero.
        if (text === '' || Number.isNaN(parsed) || parsed === value) return
        onCommit(parsed)
      }}
    />
  )
}

function Result({ result }: { result?: TestResult | null }) {
  if (!result) return null
  return (
    <span className={`flex items-center gap-1.5 text-sm ${
      result.success ? 'text-success' : 'text-destructive'}`}>
      {result.success ? <CheckCircle className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
      {result.message}
    </span>
  )
}

/** What an unreadable stored rule is called: its name, else its kind, else its place. */
function ruleLabel(raw: unknown): string {
  if (raw && typeof raw === 'object') {
    const r = raw as { name?: unknown; type?: unknown }
    if (typeof r.name === 'string' && r.name.trim()) return `“${r.name.trim().slice(0, 60)}”`
    if (typeof r.type === 'string') return r.type
  }
  return typeof raw === 'string' ? `“${raw.slice(0, 60)}”` : 'A rule'
}

function RuleCard({ rule, typeName, alerting, notReady, unmeasured, unmeasuredFor, busy, options,
                   onChange, onDelete, onEdit }: {
  options: RuleOptions | null
  onEdit: () => void
  rule: AlertRule
  /** The label of its kind ("Board failure"). */
  typeName?: string
  alerting: boolean
  notReady: string[]
  unmeasured: boolean
  unmeasuredFor: number | null
  busy: boolean
  onChange: (changes: Partial<AlertRule>) => void
  onDelete: () => void
}) {
  const params = rule.params
  const transports = rule.transports
  // While a field is being typed in, the draft wins; once it is committed the
  // server's own value (which it may have clamped) is what shows.
  const [draft, setDraft] = useState<Record<string, string | undefined>>({})

  const toggleTransport = (name: string, on: boolean) => {
    const next = on ? [...transports, name] : transports.filter((t) => t !== name)
    onChange({ transports: next })
  }

  // Each rule type shows only the fields it has.
  // A rule made with the rule builder is read back as a sentence and changed
  // in the builder; the built-in types keep their few fields here.
  const built = rule.type === 'measurement'
  const hasThreshold = !built && 'threshold' in params
  const hasSeconds = !built && 'seconds' in params
  const hasMetric = !built && 'metric' in params
  const hasPoll = !built && 'poll_seconds' in params
  const hasRunOnly = !built && 'during_run_only' in params
  const severity = (rule.severity ?? 'warning') as Severity
  const repeat = rule.repeat_seconds ?? 0

  return (
    <div className={`rounded-lg border p-4 ${alerting ? 'border-destructive' : ''}`}>
      {/* The delete button stays on the first line, at the right; the
          badges wrap under the name on a phone instead of squeezing it. */}
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
          <Switch aria-label={`Alert "${rule.name}" on`} checked={rule.enabled} disabled={busy}
                  onCheckedChange={(checked) => onChange({ enabled: checked })} />
          <div>
            <p className="font-medium">{rule.name}</p>
            {/* The kind of rule, by its label; not repeated when it is the name. */}
            {(built || (typeName && typeName !== rule.name)) && (
              <p className="text-xs text-muted-foreground">{built ? 'custom rule' : typeName}</p>
            )}
          </div>
          <SeverityBadge severity={severity} quiet={!rule.enabled} />
          {alerting && <Badge variant="destructive">Alerting now</Badge>}
          {rule.enabled && unmeasured && !alerting && (
            <Badge className="whitespace-nowrap bg-warning/10 text-warning"
                   title="No data to read. Check the Graphite server and the monitor.">
              nothing to measure{unmeasuredFor ? ` for ${unmeasuredFor} s` : ''}
            </Badge>
          )}
          {rule.enabled && notReady.length === rule.transports.length && (
            <Badge className="whitespace-nowrap bg-warning/10 text-warning"
                   title={rule.transports.length
                     ? `${notReady.join(' and ')} ${notReady.length === 1 ? 'is' : 'are'} off or not configured`
                     : 'No destination'}>
              reaches nobody
            </Badge>
          )}
        </div>
        <div className="flex shrink-0 items-center">
        {built && (
          <Button variant="ghost" size="icon" disabled={busy} onClick={onEdit}
                  aria-label={`Edit rule "${rule.name}"`} title="Edit">
            <Pencil className="h-4 w-4" />
          </Button>
        )}
        <ConfirmAction
          trigger={
            <Button variant="ghost" size="icon" className="shrink-0 text-destructive" disabled={busy}
                    aria-label={`Delete alert "${rule.name}"`} title="Delete">
              <Trash2 className="h-4 w-4" />
            </Button>
          }
          title={`Delete alert "${rule.name}"?`}
          description={
            <p>
              Its settings are lost. Switch it off to pause it instead.
            </p>
          }
          confirmLabel="Delete alert"
          onConfirm={onDelete}
        />
        </div>
      </div>

      {built && options && (
        <p className="mt-3 text-sm">{describeRule(rule as unknown as BuilderRule, options)}</p>
      )}

      <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {hasMetric && (
          <div className="space-y-1.5 sm:col-span-2 lg:col-span-3">
            <Label className="text-xs">Metric</Label>
            <Input value={draft.metric ?? String(params.metric ?? '')}
                   placeholder="lab.some_reading"
                   onChange={(e) => setDraft((d) => ({ ...d, metric: e.target.value }))}
                   onBlur={(e) => {
                     const value = e.target.value.trim()
                     setDraft((d) => ({ ...d, metric: undefined }))
                     if (value && value !== params.metric) {
                       onChange({ params: { ...params, metric: value } })
                     }
                   }} />
          </div>
        )}
        {hasThreshold && (
          <>
            <div className="space-y-1.5">
              <Label className="text-xs">Alert when the value is</Label>
              <Select value={String(params.comparison ?? 'below')}
                      onValueChange={(value) =>
                        onChange({ params: { ...params, comparison: value } })}>
                <SelectTrigger aria-label="Alert when the value is"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {COMPARISONS.map((c) => (
                    <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">Threshold</Label>
              <NumberField label="Threshold" value={Number(params.threshold ?? 0)} step="any"
                           draft={draft.threshold} setDraft={setDraft} field="threshold"
                           onCommit={(value) =>
                             onChange({ params: { ...params, threshold: value } })} />
            </div>
          </>
        )}
        {hasSeconds && (
          <div className="space-y-1.5">
            <Label className="text-xs">
              {rule.type === 'stalled_buffers' ? 'No data for (s)' : 'Held for (s)'}
            </Label>
            <NumberField label={rule.type === 'stalled_buffers' ? 'No data for (s)' : 'Held for (s)'} value={Number(params.seconds ?? 0)} min={0}
                         draft={draft.seconds} setDraft={setDraft} field="seconds"
                         onCommit={(value) =>
                           onChange({ params: { ...params, seconds: value } })} />
          </div>
        )}
        {hasPoll && (
          <div className="space-y-1.5">
            <Label className="text-xs">Check every (s)</Label>
            <NumberField value={Number(params.poll_seconds ?? 30)} min={5}
                         draft={draft.poll_seconds} setDraft={setDraft} field="poll_seconds"
                         onCommit={(value) =>
                           onChange({ params: { ...params, poll_seconds: value } })} />
          </div>
        )}
      </div>

      {!built && (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div className="space-y-1.5">
            <Label className="text-xs">Severity</Label>
            <Select value={severity} disabled={busy}
                    onValueChange={(value) => onChange({ severity: value as Severity })}>
              <SelectTrigger aria-label="Severity"><SelectValue /></SelectTrigger>
              <SelectContent>
                {SEVERITIES.map((s) => <SelectItem key={s} value={s}>{SEVERITY_LABELS[s]}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label className="text-xs">Repeat</Label>
            <Select value={String(repeat)} disabled={busy}
                    onValueChange={(value) => onChange({ repeat_seconds: Number(value) })}>
              <SelectTrigger aria-label="Repeat"><SelectValue /></SelectTrigger>
              <SelectContent>
                {Array.from(new Set([...REPEATS, repeat])).sort((a, b) => a - b).map((seconds) => (
                  <SelectItem key={seconds} value={String(seconds)}>
                    {seconds === 0 ? 'Never' : `Every ${durationWords(seconds)} until acknowledged`}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-3 border-t pt-3">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <span className="text-xs text-muted-foreground">Send to</span>
          {Object.entries(TRANSPORT_NAMES).map(([name, label]) => (
            <label key={name} className="flex items-center gap-2 text-sm">
              <Switch aria-label={`Send to ${label}`} checked={transports.includes(name)} disabled={busy}
                      onCheckedChange={(checked) => toggleTransport(name, checked)} />
              {label}
            </label>
          ))}
        </div>
        {hasRunOnly && (
          <label className="flex items-center gap-2 text-sm">
            <Switch aria-label="Only during a run" checked={Boolean(params.during_run_only)} disabled={busy}
                    onCheckedChange={(checked) =>
                      onChange({ params: { ...params, during_run_only: checked } })} />
            Only during a run
          </label>
        )}
      </div>
    </div>
  )
}
