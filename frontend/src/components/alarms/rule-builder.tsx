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
  previewVerdict, previewWords, ruleProblems, splitDuration, unitOf, unknownFields,
  type Applies, type BuilderRule, type Condition, type DurationUnit, type OnCritical, type RuleOptions,
  type RuleParams, type RulePreview, type Severity, type SourceKey,
} from '@/lib/alarm-rules'
import { previewRule, serverMessage } from '@/lib/alarms-api'
import { cn } from '@/lib/utils'

const ALL_BOARDS = '__all__'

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
        if (!cancelled) setPreview({ available: false, reason: serverMessage(error, 'The rule could not be tried on the past.') })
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
      setRefusal(serverMessage(error, 'The rule was not saved.'))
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
            <DialogTitle>{editing ? 'Change the rule' : 'New rule'}</DialogTitle>
            <DialogDescription>
              Choose what to watch and when it is wrong. The sentence at the bottom reads the rule back.
            </DialogDescription>
          </DialogHeader>

          {!editing && (
            <section aria-label="Ready-made rules" className="space-y-2">
              <p className="text-sm font-medium">Start from a ready-made rule</p>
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

                {spec?.needs.includes('board') && (
                  <Field label="Board" htmlFor="rb-board">
                    <Select value={p.board || (p.source === 'channel_rate' ? '' : ALL_BOARDS)}
                            onValueChange={(value) => setParams({ board: value === ALL_BOARDS ? '' : value })}>
                      <SelectTrigger id="rb-board"><SelectValue placeholder="Choose a board" /></SelectTrigger>
                      <SelectContent>
                        {p.source !== 'channel_rate' && <SelectItem value={ALL_BOARDS}>All boards together</SelectItem>}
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
                           hint="Empty: where this experiment writes its data.">
                      <Input id="rb-path" value={p.path} placeholder="where the data are written"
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
                <DurationField id="rb-seconds" label="It has to hold for" seconds={p.seconds}
                               hint="0: the alarm starts at once."
                               onChange={(seconds) => setParams({ seconds })} />
                {(p.condition === 'above' || p.condition === 'below' || p.condition === 'outside') && (
                  <Field label={`Margin to clear${unit ? ` (${unit})` : ''}`} htmlFor="rb-hysteresis"
                         hint="How far back inside the limit the value has to be before the alarm ends. Keeps a value sitting on its limit from raising one alarm after another.">
                    <NumericInput id="rb-hysteresis" step="any" min={0} value={p.hysteresis}
                                  onValueChange={(value) => setParams({ hysteresis: Math.max(0, value) })} />
                  </Field>
                )}
                <DurationField id="rb-clear" label="And stay back for" seconds={p.clear_seconds}
                               hint="How long it has to be fine before the alarm ends."
                               onChange={(seconds) => setParams({ clear_seconds: seconds })} />
              </div>
            </Section>

            {/* ── how grave, and when ── */}
            <Section title="3. How serious, and when it applies">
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
                         hint="Stopping a run cannot be undone: choose it only for what makes the data useless.">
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
                          This experiment has no run types (Settings → Run fields).
                        </span>
                      )}
                    </div>
                  </fieldset>
                )}
              </div>
            </Section>

            {/* ── what to say, to whom ── */}
            <Section title="4. What to say, and to whom">
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Name" htmlFor="rb-name" hint="The title of the alarm and of its messages.">
                  <Input id="rb-name" value={rule.name} maxLength={80} placeholder="Named after what it watches"
                         onChange={(e) => setRule((r) => ({ ...r, name: e.target.value }))} />
                </Field>
                <DurationField id="rb-repeat" label="Say it again every" seconds={rule.repeat_seconds}
                               hint="0: it is said once. Otherwise it repeats until someone acknowledges it (at least every minute)."
                               onChange={(seconds) => setRule((r) => ({ ...r, repeat_seconds: seconds }))} />
              </div>
              <div className="mt-3 space-y-1.5">
                <Label htmlFor="rb-message" className="text-xs">Message (optional)</Label>
                <Textarea id="rb-message" ref={messageRef} rows={2} value={p.message} maxLength={500}
                          placeholder="Empty: WebDAQ writes the sentence itself."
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
                    {strangers.map((s) => `{${s}}`).join(', ')} {strangers.length === 1 ? 'is' : 'are'} not
                    known and will be sent as typed.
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
                    Sent nowhere: the alarm is only shown on the pages and in the logbook.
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
                      {preview ? previewWords(preview) : 'Trying the rule on the last 24 hours…'}
                      {verdict === 'noisy' && ' That is a lot: a longer duration or a margin would make it quieter.'}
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
              {editing ? 'Save the rule' : 'Add the rule'}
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
