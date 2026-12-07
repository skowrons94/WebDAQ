'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import { History, Loader2, Search } from 'lucide-react'

import { MetricBrowser } from '@/components/stats/metric-browser'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import {
  APPLIES_LABELS, CONDITION_LABELS, ON_CRITICAL_LABELS, RATE_LABELS, SEVERITY_HINTS, SEVERITY_LABELS,
  changeCondition, changeSource, describeRule, emptyRule, exampleMessage, fromTemplate, joinDuration,
  nameCurrentMonitors, previewVerdict, previewWords, ruleProblems, sourceNames, splitDuration, unitOf, unknownFields,
  type Applies, type BuilderRule, type Condition, type DurationUnit, type OnCritical, type RuleOptions,
  type RuleParams, type RulePreview, type Severity, type SourceKey,
} from '@/lib/alarm-rules'
import { previewRule, serverMessage } from '@/lib/alarms-api'
import { getCurrentMonitors, getSlowMetrics, type CurrentMonitor, type SlowMetric } from '@/lib/api'
import { cn } from '@/lib/utils'

const ALL_BOARDS = '__all__'
const SUM = '__sum__'

type Props = {
  open: boolean
  onOpenChange: (open: boolean) => void
  options: RuleOptions
  /** The rule being changed; none for a new one. */
  rule?: BuilderRule | null
  /** The transports a new rule is sent to unless the person says otherwise. */
  defaultTransports: string[]
  /** Saves the rule; rejects with the server's sentence when it is refused. */
  onSave: (rule: BuilderRule) => Promise<void>
}

/**
 * The rule builder: what to watch, when it is wrong, for how long, how grave,
 * when it applies, what to say and to whom — read back as one sentence, and
 * tried on the last day of stored values before it is saved.
 */
export function RuleBuilder({ open, onOpenChange, options, rule: editing, defaultTransports, onSave }: Props) {
  const [rule, setRule] = useState<BuilderRule>(() => editing ?? emptyRule(options, defaultTransports))
  const [browsing, setBrowsing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [refusal, setRefusal] = useState<string | null>(null)
  const [preview, setPreview] = useState<RulePreview | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const messageRef = useRef<HTMLTextAreaElement>(null)
  // What the slow-control and current-monitor sources can watch.
  const [slowMetrics, setSlowMetrics] = useState<SlowMetric[]>([])
  const [monitors, setMonitors] = useState<CurrentMonitor[]>([])

  // A fresh form every time the dialog opens.
  useEffect(() => {
    if (!open) return
    setRule(editing ? { ...editing, params: { ...options.defaults, ...editing.params } }
      : emptyRule(options, defaultTransports))
    setRefusal(null)
    setPreview(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, editing])

  const p = rule.params
  const spec = options.sources.find((s) => s.key === p.source)
  // The reading the rule watches, found by its ids first: a renamed device
  // or reading is still the one chosen.
  const slowSelected = (p.device && p.reading
    ? slowMetrics.find((m) => m.device === p.device && m.reading === p.reading)?.metric : undefined) ?? p.metric

  useEffect(() => {
    if (!open) return
    if (p.source === 'slow_control') {
      getSlowMetrics().then((list) => {
        const all = Array.isArray(list) ? list : []
        all.forEach((m) => {
          sourceNames.set(`slow_control:${m.metric}`, m.label)
          sourceNames.set(`slow_control:${m.device}:${m.reading}`, m.label)
        })
        setSlowMetrics(all)
      }).catch(() => setSlowMetrics([]))
    }
    if (p.source === 'current_monitor') {
      getCurrentMonitors().then((r) => {
        // Every monitor is named (a rule keeps working when its monitor
        // becomes the charge source); the others are offered.
        nameCurrentMonitors(r.monitors)
        setMonitors(r.monitors.filter((m) => !m.is_charge_source || m.id === p.monitor))
      }).catch(() => setMonitors([]))
    }
  }, [open, p.source])
  const monitor = monitors.find((m) => m.id === p.monitor)
  const monitorChannels = monitor && monitor.reading && typeof monitor.reading === 'object'
    ? Object.keys(monitor.reading).length : 0
  const problems = useMemo(() => ruleProblems(rule, spec), [rule, spec])
  const unit = unitOf(p, spec)
  const setParams = (changes: Partial<RuleParams>) => setRule((r) => ({ ...r, params: { ...r.params, ...changes } }))

  // Try the rule on the past a moment after the last change, while it can be.
  const previewKey = JSON.stringify(p)
  useEffect(() => {
    if (!open) return
    if (problems.length > 0) {
      setPreview(null)
      return
    }
    let cancelled = false
    const timer = setTimeout(async () => {
      setPreviewing(true)
      try {
        const result = await previewRule(rule)
        if (!cancelled) setPreview(result)
      } catch (error) {
        if (!cancelled) setPreview({ available: false, reason: serverMessage(error, 'Could not test the rule on past data.') })
      } finally {
        if (!cancelled) setPreviewing(false)
      }
    }, 600)
    return () => { cancelled = true; clearTimeout(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, previewKey, problems.length])

  async function save() {
    setSaving(true)
    setRefusal(null)
    try {
      await onSave({ ...rule, name: rule.name.trim() })
      onOpenChange(false)
    } catch (error) {
      setRefusal(serverMessage(error, 'Rule not saved.'))
    } finally {
      setSaving(false)
    }
  }

  function insertField(key: string) {
    const box = messageRef.current
    const at = box?.selectionStart ?? p.message.length
    const text = `${p.message.slice(0, at)}{${key}}${p.message.slice(box?.selectionEnd ?? at)}`
    setParams({ message: text })
    requestAnimationFrame(() => {
      box?.focus()
      box?.setSelectionRange(at + key.length + 2, at + key.length + 2)
    })
  }

  const strangers = unknownFields(p.message, options.message_fields.map((f) => f.key))
  const verdict = previewVerdict(preview)
  const boardChannels = options.boards.find((b) => b.id === p.board)?.channels ?? 0

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="max-h-[92vh] w-[calc(100%-1rem)] max-w-3xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editing ? 'Edit rule' : 'New rule'}</DialogTitle>
            <DialogDescription className="sr-only">
              Alarm rule
            </DialogDescription>
          </DialogHeader>

          {!editing && (
            <section aria-label="Templates" className="space-y-2">
              <p className="text-sm font-medium">Start from a template</p>
              <div className="flex flex-wrap gap-2">
                {options.templates.map((template) => (
                  <Button key={template.key} type="button" size="sm" variant="outline" title={template.description}
                          className="h-auto whitespace-normal py-1.5 text-left"
                          onClick={() => setRule(fromTemplate(template, options, rule.transports))}>
                    {template.title}
                  </Button>
                ))}
              </div>
            </section>
          )}

          <div className="space-y-5">
            {/* ── what ── */}
            <Section title="1. What to watch">
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Source" htmlFor="rb-source">
                  <Select value={p.source}
                          onValueChange={(value) => {
                            const next = options.sources.find((s) => s.key === (value as SourceKey))
                            if (next) setParams(changeSource(p, next))
                          }}>
                    <SelectTrigger id="rb-source"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {options.sources.map((source) => (
                        <SelectItem key={source.key} value={source.key}>{source.label}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
                <p className="self-end text-xs text-muted-foreground sm:pb-2">{spec?.description}</p>

                {p.source === 'metric' && (
                  <>
                    <Field label="Value" htmlFor="rb-metric" className="sm:col-span-2">
                      <div className="flex gap-2">
                        <Input id="rb-metric" value={p.metric} placeholder="lab.vacuum.pressure"
                               onChange={(e) => setParams({ metric: e.target.value.trim() })} />
                        <Button type="button" variant="outline" className="shrink-0" onClick={() => setBrowsing(true)}>
                          <Search className="mr-1.5 h-4 w-4" aria-hidden="true" />
                          Browse
                        </Button>
                      </div>
                    </Field>
                    <Field label="Unit (optional)" htmlFor="rb-unit">
                      <Input id="rb-unit" value={p.unit} maxLength={16} placeholder="mbar"
                             onChange={(e) => setParams({ unit: e.target.value })} />
                    </Field>
                  </>
                )}

                {p.source === 'slow_control' && (
                  <Field label="Reading" htmlFor="rb-slow" className="sm:col-span-2">
                    <Select value={slowSelected || undefined}
                            onValueChange={(value) => {
                              const m = slowMetrics.find((x) => x.metric === value)
                              setParams({ metric: value, device: m?.device ?? '', reading: m?.reading ?? '', unit: m?.unit ?? '' })
                            }}>
                      <SelectTrigger id="rb-slow">
                        <SelectValue placeholder={slowMetrics.length ? 'Choose' : 'No gauge or pump reading'} />
                      </SelectTrigger>
                      <SelectContent>
                        {slowMetrics.map((m) => (
                          <SelectItem key={m.metric} value={m.metric}>{m.label}{m.unit ? ` (${m.unit})` : ''}</SelectItem>
                        ))}
                        {slowSelected && !slowMetrics.some((m) => m.metric === slowSelected) && (
                          <SelectItem value={slowSelected}>{slowSelected} (not found)</SelectItem>
                        )}
                      </SelectContent>
                    </Select>
                  </Field>
                )}

                {p.source === 'current_monitor' && (
                  <>
                    <Field label="Monitor" htmlFor="rb-monitor">
                      <Select value={p.monitor || undefined} onValueChange={(value) => setParams({ monitor: value, channel: null })}>
                        <SelectTrigger id="rb-monitor">
                          <SelectValue placeholder={monitors.length ? 'Choose' : 'No other monitor'} />
                        </SelectTrigger>
                        <SelectContent>
                          {monitors.map((m) => <SelectItem key={m.id} value={m.id}>{m.label}</SelectItem>)}
                          {p.monitor && !monitors.some((m) => m.id === p.monitor) && (
                            <SelectItem value={p.monitor}>{p.monitor} (not found)</SelectItem>
                          )}
                        </SelectContent>
                      </Select>
                    </Field>
                    {monitorChannels > 0 && (
                      <Field label="Channel" htmlFor="rb-monitor-channel">
                        <Select value={p.channel === null || p.channel === undefined ? SUM : String(p.channel)}
                                onValueChange={(value) => setParams({ channel: value === SUM ? null : Number(value) })}>
                          <SelectTrigger id="rb-monitor-channel"><SelectValue /></SelectTrigger>
                          <SelectContent>
                            <SelectItem value={SUM}>Sum of the channels</SelectItem>
                            {Array.from({ length: monitorChannels }, (_, i) => (
                              <SelectItem key={i} value={String(i)}>Channel {i}</SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </Field>
                    )}
                  </>
                )}

                {spec?.needs.includes('board') && (
                  <Field label="Board" htmlFor="rb-board">
                    <Select value={p.board || (p.source === 'channel_rate' ? '' : ALL_BOARDS)}
                            onValueChange={(value) => setParams({ board: value === ALL_BOARDS ? '' : value })}>
                      <SelectTrigger id="rb-board"><SelectValue placeholder="Choose" /></SelectTrigger>
                      <SelectContent>
                        {p.source !== 'channel_rate' && <SelectItem value={ALL_BOARDS}>All boards</SelectItem>}
                        {options.boards.map((board) => (
                          <SelectItem key={board.id} value={board.id}>
                            Board {board.id}{board.name ? ` (${board.name})` : ''}
                          </SelectItem>
                        ))}
                        {/* A board a saved rule names that is not configured now. */}
                        {p.board && !options.boards.some((b) => b.id === p.board) && (
                          <SelectItem value={p.board}>Board {p.board} (not configured)</SelectItem>
                        )}
                      </SelectContent>
                    </Select>
                  </Field>
                )}
                {p.source === 'channel_rate' && (
                  <Field label="Channel" htmlFor="rb-channel">
                    <NumericInput id="rb-channel" min={0} max={Math.max(0, boardChannels - 1) || undefined} step={1}
                                  value={p.channel ?? 0}
                                  onValueChange={(value) => setParams({ channel: Math.max(0, Math.round(value)) })} />
                  </Field>
                )}
                {spec?.needs.includes('rate') && (
                  <Field label="Counting" htmlFor="rb-rate">
                    <Select value={p.rate} onValueChange={(value) => setParams({ rate: value })}>
                      <SelectTrigger id="rb-rate"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        {options.rates.map((rate) => (
                          <SelectItem key={rate} value={rate}>{RATE_LABELS[rate] ?? rate}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                )}
                {p.source === 'disk_free' && (
                  <>
                    <Field label="Measured in" htmlFor="rb-measure">
                      <Select value={p.measure}
                              onValueChange={(value) => setParams({ measure: value as RuleParams['measure'] })}>
                        <SelectTrigger id="rb-measure"><SelectValue /></SelectTrigger>
                        <SelectContent>
                          <SelectItem value="percent">Percent of the disk</SelectItem>
                          <SelectItem value="gigabytes">Gigabytes</SelectItem>
                        </SelectContent>
                      </Select>
                    </Field>
                    <Field label="Folder (optional)" htmlFor="rb-path"
                           hint="Empty: the data folder.">
                      <Input id="rb-path" value={p.path} placeholder="data folder"
                             onChange={(e) => setParams({ path: e.target.value })} />
                    </Field>
                  </>
                )}
              </div>
            </Section>

            {/* ── when ── */}
            <Section title="2. When it is wrong">
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label="Condition" htmlFor="rb-condition">
                  <Select value={p.condition}
                          onValueChange={(value) => setParams(changeCondition(p, value as Condition))}>
                    <SelectTrigger id="rb-condition"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {(spec?.conditions ?? options.conditions).map((condition) => (
                        <SelectItem key={condition} value={condition}>{CONDITION_LABELS[condition]}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>

                {(p.condition === 'above' || p.condition === 'below') && (
                  <Field label={`Limit${unit ? ` (${unit})` : ''}`} htmlFor="rb-threshold">
                    <NumericInput id="rb-threshold" step="any" value={p.threshold}
                                  onValueChange={(value) => setParams({ threshold: value })} />
                  </Field>
                )}
                {p.condition === 'outside' && (
                  <>
                    <Field label={`From${unit ? ` (${unit})` : ''}`} htmlFor="rb-low">
                      <NumericInput id="rb-low" step="any" value={p.low}
                                    onValueChange={(value) => setParams({ low: value })} />
                    </Field>
                    <Field label={`To${unit ? ` (${unit})` : ''}`} htmlFor="rb-high">
                      <NumericInput id="rb-high" step="any" value={p.high}
                                    onValueChange={(value) => setParams({ high: value })} />
                    </Field>
                  </>
                )}
                {p.condition === 'no_data' && (
                  <DurationField id="rb-nodata" label="No data for" seconds={p.no_data_seconds}
                                 onChange={(seconds) => setParams({ no_data_seconds: seconds })} />
                )}
                {p.condition === 'changed' && (
                  <>
                    <Field label="By more than (%)" htmlFor="rb-percent">
                      <NumericInput id="rb-percent" step="any" min={0} value={p.percent}
                                    onValueChange={(value) => setParams({ percent: value })} />
                    </Field>
                    <DurationField id="rb-within" label="Within" seconds={p.within_seconds}
                                   onChange={(seconds) => setParams({ within_seconds: seconds })} />
                  </>
                )}
                {p.condition === 'equals' && (spec?.values ? (
                  <Field label="State" htmlFor="rb-equals">
                    <Select value={String(p.equals)} onValueChange={(value) => setParams({ equals: Number(value) })}>
                      <SelectTrigger id="rb-equals"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        {spec.values.map((item) => (
                          <SelectItem key={item.value} value={String(item.value)}>{item.label}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                ) : (
                  <Field label={`Value${unit ? ` (${unit})` : ''}`} htmlFor="rb-equals">
                    <NumericInput id="rb-equals" step="any" value={p.equals}
                                  onValueChange={(value) => setParams({ equals: value })} />
                  </Field>
                ))}
              </div>

              <div className="mt-3 grid gap-3 sm:grid-cols-3">
                <DurationField id="rb-seconds" label="For at least" seconds={p.seconds}
                               hint="0 raises it at once."
                               onChange={(seconds) => setParams({ seconds })} />
                {(p.condition === 'above' || p.condition === 'below' || p.condition === 'outside') && (
                  <Field label={`Margin to clear${unit ? ` (${unit})` : ''}`} htmlFor="rb-hysteresis"
                         hint="How far inside the limit the value must return to clear the alarm.">
                    <NumericInput id="rb-hysteresis" step="any" min={0} value={p.hysteresis}
                                  onValueChange={(value) => setParams({ hysteresis: Math.max(0, value) })} />
                  </Field>
                )}
                <DurationField id="rb-clear" label="And stay back for" seconds={p.clear_seconds}
                               hint="Before the alarm clears."
                               onChange={(seconds) => setParams({ clear_seconds: seconds })} />
              </div>
            </Section>

            {/* ── how grave, and when ── */}
            <Section title="3. Severity and when">
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Severity" htmlFor="rb-severity" hint={SEVERITY_HINTS[rule.severity]}>
                  <Select value={rule.severity}
                          onValueChange={(value) => setRule((r) => ({
                            ...r, severity: value as Severity,
                            on_critical: value === 'critical' ? r.on_critical : 'none',
                          }))}>
                    <SelectTrigger id="rb-severity"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {options.severities.map((severity) => (
                        <SelectItem key={severity} value={severity}>{SEVERITY_LABELS[severity]}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
                {rule.severity === 'critical' && (
                  <Field label="During a run" htmlFor="rb-oncritical"
                         hint="Stopping a run cannot be undone.">
                    <Select value={rule.on_critical}
                            onValueChange={(value) => setRule((r) => ({ ...r, on_critical: value as OnCritical }))}>
                      <SelectTrigger id="rb-oncritical"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        {options.on_critical.map((action) => (
                          <SelectItem key={action} value={action}>{ON_CRITICAL_LABELS[action]}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                )}
                <Field label="Applies" htmlFor="rb-applies">
                  <Select value={p.applies} onValueChange={(value) => setParams({ applies: value as Applies })}>
                    <SelectTrigger id="rb-applies"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {options.applies.map((applies) => (
                        <SelectItem key={applies} value={applies}>{APPLIES_LABELS[applies]}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
                {p.applies === 'run_types' && (
                  <fieldset className="space-y-1.5">
                    <legend className="text-xs font-medium">Run types</legend>
                    <div className="flex flex-wrap gap-x-4 gap-y-2">
                      {options.run_types.map((type) => (
                        <label key={type.value} className="flex items-center gap-2 text-sm">
                          <Checkbox checked={p.run_types.includes(type.value)}
                                    onCheckedChange={(checked) => setParams({
                                      run_types: checked === true ? [...p.run_types, type.value]
                                        : p.run_types.filter((t) => t !== type.value),
                                    })} />
                          {type.label}
                        </label>
                      ))}
                      {options.run_types.length === 0 && (
                        <span className="text-xs text-muted-foreground">
                          No run types. Add them in Settings, Run fields.
                        </span>
                      )}
                    </div>
                  </fieldset>
                )}
              </div>
            </Section>

            {/* ── what to say, to whom ── */}
            <Section title="4. Message and recipients">
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Name" htmlFor="rb-name" hint="Also the message title.">
                  <Input id="rb-name" value={rule.name} maxLength={80} placeholder="From what it watches"
                         onChange={(e) => setRule((r) => ({ ...r, name: e.target.value }))} />
                </Field>
                <DurationField id="rb-repeat" label="Repeat every" seconds={rule.repeat_seconds}
                               hint="0 sends once. Repeats until acknowledged, 1 min minimum."
                               onChange={(seconds) => setRule((r) => ({ ...r, repeat_seconds: seconds }))} />
              </div>
              <div className="mt-3 space-y-1.5">
                <Label htmlFor="rb-message" className="text-xs">Message (optional)</Label>
                <Textarea id="rb-message" ref={messageRef} rows={2} value={p.message} maxLength={500}
                          placeholder="Empty: written for you"
                          onChange={(e) => setParams({ message: e.target.value })} />
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-xs text-muted-foreground">Insert:</span>
                  {options.message_fields.map((field) => (
                    <button key={field.key} type="button" title={field.meaning}
                            className="rounded border px-1.5 py-0.5 font-mono text-xs hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                            onClick={() => insertField(field.key)}>
                      {`{${field.key}}`}
                    </button>
                  ))}
                </div>
                {strangers.length > 0 && (
                  <p className="text-xs text-warning">
                    {strangers.map((s) => `{${s}}`).join(', ')} {strangers.length === 1 ? 'is' : 'are'} unknown,
                    sent as typed.
                  </p>
                )}
                <p className="rounded-md bg-muted px-3 py-2 text-xs">
                  <span className="text-muted-foreground">For example: </span>{exampleMessage(rule, spec)}
                </p>
              </div>
              <fieldset className="mt-3 space-y-1.5">
                <legend className="text-xs font-medium">Send to</legend>
                <div className="flex flex-wrap gap-x-5 gap-y-2">
                  {options.transports.map((transport) => (
                    <label key={transport.key} className="flex items-center gap-2 text-sm">
                      <Checkbox checked={rule.transports.includes(transport.key)}
                                onCheckedChange={(checked) => setRule((r) => ({
                                  ...r, transports: checked === true ? [...r.transports, transport.key]
                                    : r.transports.filter((t) => t !== transport.key),
                                }))} />
                      {transport.label}
                    </label>
                  ))}
                </div>
                {rule.transports.length === 0 && (
                  <p className="text-xs text-muted-foreground">
                    Sent nowhere. Shown on the pages and in the logbook.
                  </p>
                )}
              </fieldset>
            </Section>

            {/* ── read back, and tried on the past ── */}
            <section aria-live="polite" className="space-y-2 rounded-lg border bg-muted/40 p-3">
              {problems.length > 0 ? (
                <ul className="list-inside list-disc text-sm text-destructive">
                  {problems.map((problem) => <li key={problem}>{problem}</li>)}
                </ul>
              ) : (
                <>
                  <p className="text-sm font-medium">{describeRule(rule, options)}</p>
                  <p className={cn('flex items-start gap-1.5 text-sm',
                    verdict === 'noisy' ? 'text-warning' : 'text-muted-foreground')}>
                    {previewing
                      ? <Loader2 className="mt-0.5 h-4 w-4 shrink-0 animate-spin" aria-hidden="true" />
                      : <History className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />}
                    <span>
                      {preview ? previewWords(preview) : 'Testing on the last 24 hours…'}
                      {verdict === 'noisy' && ' Too often? Add a duration or a margin.'}
                    </span>
                  </p>
                </>
              )}
              {refusal && <p role="alert" className="text-sm text-destructive">{refusal}</p>}
            </section>
          </div>

          <DialogFooter className="gap-2 sm:gap-0">
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="button" disabled={saving || problems.length > 0} onClick={save}>
              {saving && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" aria-hidden="true" />}
              {editing ? 'Save rule' : 'Add rule'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <MetricBrowser open={browsing} onOpenChange={setBrowsing}
                     onSelect={(path) => { setParams({ metric: path }); setBrowsing(false) }} />
    </>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-semibold">{title}</h3>
      {children}
    </section>
  )
}

function Field({ label, htmlFor, hint, className, children }: {
  label: string
  htmlFor: string
  hint?: string
  className?: string
  children: React.ReactNode
}) {
  return (
    <div className={cn('space-y-1.5', className)}>
      <Label htmlFor={htmlFor} className="text-xs">{label}</Label>
      {children}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  )
}

/** A time as a number and its unit (seconds, minutes, hours). */
function DurationField({ id, label, seconds, hint, onChange }: {
  id: string
  label: string
  seconds: number
  hint?: string
  onChange: (seconds: number) => void
}) {
  // The unit is the person's choice while they type (90 s stays "90 s"); a
  // value that arrives from elsewhere — a template, the rule being opened —
  // is shown in the unit that suits it.
  const [unit, setUnit] = useState<DurationUnit>(() => splitDuration(seconds).unit)
  const emitted = useRef(seconds)
  useEffect(() => {
    if (seconds !== emitted.current) {
      emitted.current = seconds
      setUnit(splitDuration(seconds).unit)
    }
  }, [seconds])
  const shown = seconds / (unit === 'h' ? 3600 : unit === 'min' ? 60 : 1)
  const emit = (value: number) => {
    emitted.current = value
    onChange(value)
  }
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id} className="text-xs">{label}</Label>
      <div className="flex gap-2">
        <NumericInput id={id} min={0} step="any" value={Number(shown.toFixed(3))} className="min-w-0"
                      onValueChange={(value) => emit(joinDuration(value, unit))} />
        <Select value={unit}
                onValueChange={(value) => {
                  setUnit(value as DurationUnit)
                  emit(joinDuration(shown, value as DurationUnit))
                }}>
          <SelectTrigger className="w-28 shrink-0" aria-label={`${label}: unit`}><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="s">seconds</SelectItem>
            <SelectItem value="min">minutes</SelectItem>
            <SelectItem value="h">hours</SelectItem>
          </SelectContent>
        </Select>
      </div>
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  )
}
