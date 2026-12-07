import { clockParts, formatDateTime, formatTime } from '@/lib/datetime'
import { pressureText } from '@/lib/slow-control'
// The rule builder's own arithmetic, and the words the alarm pages use.
//
// Nothing here touches the page or the server: what a rule watches and how it
// reads in a sentence, what is wrong with a half-filled rule, how long "for 2
// minutes" is in seconds, which alarm is new enough to ring for. The server
// checks every rule again when it is saved (services/alarm_rules.py) — these
// functions are there so that the person sees the problem before pressing Save.

export type Severity = 'info' | 'warning' | 'critical'
export type Condition = 'above' | 'below' | 'outside' | 'no_data' | 'changed' | 'equals'
export type Applies = 'always' | 'run' | 'no_run' | 'run_types'
export type OnCritical = 'none' | 'mark_run' | 'stop_run'
export type SourceKey =
  | 'metric' | 'board_rate' | 'channel_rate' | 'beam_current' | 'run_state' | 'run_duration'
  | 'disk_free' | 'since_last_event' | 'since_last_backup' | 'board_link'
  | 'slow_control' | 'current_monitor'

export const SEVERITIES: Severity[] = ['info', 'warning', 'critical']

export interface RuleParams {
  source: SourceKey
  metric: string
  /** The current monitor watched (source current_monitor), by id. */
  monitor?: string
  /** The slow-control reading watched (source slow_control), by device and
   *  reading id: kept through a rename. `metric` is its stored name now. */
  device?: string
  reading?: string
  board: string
  channel: number | null
  rate: string
  measure: 'percent' | 'gigabytes'
  path: string
  condition: Condition
  threshold: number
  low: number
  high: number
  no_data_seconds: number
  percent: number
  within_seconds: number
  equals: number
  seconds: number
  hysteresis: number
  clear_seconds: number
  applies: Applies
  run_types: string[]
  message: string
  unit: string
  poll_seconds: number
}

export interface BuilderRule {
  id?: string
  type: 'measurement'
  name: string
  enabled: boolean
  severity: Severity
  repeat_seconds: number
  on_critical: OnCritical
  transports: string[]
  params: RuleParams
}

export interface SourceSpec {
  key: SourceKey
  label: string
  description: string
  needs: string[]
  unit: string
  history: boolean
  conditions: Condition[]
  values?: { value: number; label: string }[]
}

export interface RuleTemplate {
  key: string
  title: string
  description: string
  rule: { name: string; severity: Severity; repeat_seconds: number; params: Partial<RuleParams> }
}

export interface RuleOptions {
  sources: SourceSpec[]
  conditions: Condition[]
  severities: Severity[]
  applies: Applies[]
  on_critical: OnCritical[]
  rates: string[]
  transports: { key: string; label: string }[]
  defaults: RuleParams
  message_fields: { key: string; meaning: string }[]
  templates: RuleTemplate[]
  boards: { id: string; name: string; channels: number }[]
  run_types: { value: string; label: string }[]
}

/** What a person hides when they hide an alarm for a while: its rule (and board). */
export function alarmHideKey(alarm: Pick<Alarm, 'rule_id' | 'subject'>): string {
  const part = (v: string) => v.replace(/[^A-Za-z0-9_.\-]/g, '_')
  return `alarm:${part(alarm.rule_id)}${alarm.subject ? `:${part(String(alarm.subject))}` : ''}`
}

export interface Alarm {
  id: string
  rule_id: string
  rule_type: string
  rule_name: string
  subject: string
  severity: Severity
  title: string
  lines: string[]
  value: number | string | null
  /** The watched value now, while the alarm is on (when the server tells it). */
  current_value?: number | string | null
  current_unit?: string
  current_at?: number | null
  run_number: number | null
  state: 'active' | 'acknowledged' | 'cleared'
  started_at: number
  acknowledged_at: number | null
  acknowledged_by: string | null
  comment: string
  cleared_at: number | null
  clear_reason: string
  last_notified_at: number | null
  notifications: number
  logbook_entry: string | null
  action: string
}

export interface MuteState {
  by: string
  at: number
  until: number | null
  until_run_end: boolean
  run_number: number | null
  reason: string
}

export interface TransportHealth {
  failures: number
  failing: boolean
  last_error: string
  last_failure_at: number | null
  last_success_at: number | null
  total_failures: number
  sent_last_hour: number
  suppressed: number
  waiting: number
}

export interface RulePreview {
  available: boolean
  reason?: string
  fired?: number
  hours?: number
  points?: number | null
  active_at_end?: boolean
  episodes?: { start: number; end: number | null; value: number | null }[]
}

// ── Words ────────────────────────────────────────────────────────────────────

export const CONDITION_LABELS: Record<Condition, string> = {
  above: 'is above',
  below: 'is below',
  outside: 'is outside the band',
  no_data: 'sends no data for',
  changed: 'changes by more than',
  equals: 'is',
}

export const SEVERITY_LABELS: Record<Severity, string> = {
  info: 'Information',
  warning: 'Warning',
  critical: 'Critical',
}

export const SEVERITY_HINTS: Record<Severity, string> = {
  info: 'Not written to the logbook.',
  warning: 'Someone should look at it.',
  critical: 'Data at risk. Can also flag or stop the run.',
}

export const APPLIES_LABELS: Record<Applies, string> = {
  always: 'Always',
  run: 'Only during a run',
  no_run: 'Only when no run is going',
  run_types: 'Only during runs of some types',
}

export const ON_CRITICAL_LABELS: Record<OnCritical, string> = {
  none: 'Only tell people',
  mark_run: 'Also flag the run as bad',
  stop_run: 'Also stop the run',
}

export const RATE_LABELS: Record<string, string> = {
  event_rate: 'Events',
  pileup_rate: 'Pile-ups',
  lost_rate: 'Lost events',
  satu_rate: 'Saturations',
}

export const WEBHOOK_FORMAT_LABELS: Record<string, string> = {
  json: 'Plain JSON (for a script)',
  slack: 'Slack-compatible',
  mattermost: 'Mattermost',
  teams: 'Microsoft Teams',
  ntfy: 'ntfy',
}

export function severityRank(severity: string | undefined): number {
  return severity === 'critical' ? 0 : severity === 'warning' ? 1 : 2
}

/** The gravest severity among these alarms, or null when there are none. */
export function worstSeverity(alarms: Pick<Alarm, 'severity'>[]): Severity | null {
  if (alarms.length === 0) return null
  return [...alarms].sort((a, b) => severityRank(a.severity) - severityRank(b.severity))[0].severity
}

// ── Durations ────────────────────────────────────────────────────────────────

export type DurationUnit = 's' | 'min' | 'h'
const UNIT_SECONDS: Record<DurationUnit, number> = { s: 1, min: 60, h: 3600 }

/** 120 → { value: 2, unit: 'min' }: the largest unit that gives a whole number. */
export function splitDuration(seconds: number): { value: number; unit: DurationUnit } {
  const whole = Math.max(0, Math.round(Number(seconds) || 0))
  if (whole > 0 && whole % 3600 === 0) return { value: whole / 3600, unit: 'h' }
  if (whole > 0 && whole % 60 === 0) return { value: whole / 60, unit: 'min' }
  return { value: whole, unit: 's' }
}

export function joinDuration(value: number, unit: DurationUnit): number {
  if (!Number.isFinite(value) || value < 0) return 0
  return Math.round(value * UNIT_SECONDS[unit])
}

/** '45 seconds', '2 minutes', '1 hour', '1 h 30 min'. */
export function durationWords(seconds: number): string {
  const whole = Math.max(0, Math.round(Number(seconds) || 0))
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
  if (whole < 60) return plural(whole, 'second')
  if (whole < 3600) {
    return whole % 60 === 0 ? plural(whole / 60, 'minute') : `${Math.floor(whole / 60)} min ${whole % 60} s`
  }
  if (whole < 86400) {
    return whole % 3600 === 0 ? plural(whole / 3600, 'hour')
      : `${Math.floor(whole / 3600)} h ${Math.round((whole % 3600) / 60)} min`
  }
  return whole % 86400 === 0 ? plural(whole / 86400, 'day')
    : `${Math.floor(whole / 86400)} d ${Math.round((whole % 86400) / 3600)} h`
}

function number(value: number): string {
  if (!Number.isFinite(value)) return '?'
  return String(Number(value.toPrecision(4)))
}

// ── A rule in words ──────────────────────────────────────────────────────────

export function unitOf(params: RuleParams, spec?: SourceSpec): string {
  if (params.unit) return params.unit
  if (params.source === 'disk_free') return params.measure === 'percent' ? '%' : 'GB'
  return spec?.unit ?? ''
}

/**
 * What the pickers of the builder know a value by ("Chamber gauges: Target",
 * "Collimator left"), so a rule reads back in those words.
 * Keyed "slow_control:<device>:<reading>", "slow_control:<metric>" and "current_monitor:<id>".
 */
export const sourceNames = new Map<string, string>()
/** The sources whose whole list has been read into sourceNames: a name
 *  missing from one of these is something that was removed. */
export const sourcesListed = new Set<string>()

/** Read every current monitor's name (the charge source too) into sourceNames. */
export function nameCurrentMonitors(monitors: { id: string; label: string }[]) {
  monitors.forEach((m) => sourceNames.set(`current_monitor:${m.id}`, m.label))
  sourcesListed.add('current_monitor')
}

export function sourceWords(params: RuleParams, spec?: SourceSpec): string {
  const rate = (RATE_LABELS[params.rate] ?? 'Events').toLowerCase()
  switch (params.source) {
    case 'metric':
      return params.metric || 'a monitored value'
    case 'slow_control':
      return (params.device && params.reading ? sourceNames.get(`slow_control:${params.device}:${params.reading}`) : undefined)
        ?? sourceNames.get(`slow_control:${params.metric}`) ?? (params.metric || 'a slow-control reading')
    case 'current_monitor': {
      const name = sourceNames.get(`current_monitor:${params.monitor ?? ''}`)
        ?? (sourcesListed.has('current_monitor') ? 'a removed current monitor' : 'a current monitor')
      return params.channel !== null && params.channel !== undefined ? `${name} channel ${params.channel}` : name
    }
    case 'board_rate':
      return params.board ? `the rate of ${rate} of board ${params.board}` : `the total rate of ${rate}`
    case 'channel_rate':
      return `the rate of ${rate} of board ${params.board || '?'} channel ${params.channel ?? '?'}`
    case 'disk_free':
      return params.path ? `the free space on ${params.path}` : 'the free disk space'
    case 'board_link':
      return params.board ? `board ${params.board} (not connected: 1)` : 'the number of boards not connected'
    case 'beam_current':
      return 'the beam current'
    case 'run_state':
      return 'the run'
    case 'run_duration':
      return 'the length of the run'
    case 'since_last_event':
      return 'the time since the last event'
    case 'since_last_backup':
      return 'the time since the last backup'
    default:
      return spec?.label.toLowerCase() ?? 'something'
  }
}

/** Pressure units: their values span decades and read as on the gauges ("1.0e-6"). */
const PRESSURE_UNITS = new Set(['mbar', 'bar', 'pa', 'hpa', 'kpa', 'torr', 'psi'])

/** A value as the pages show it in this unit: pressures like the gauges, the rest plainly. */
export function valueInUnit(value: number, unit: string): string {
  return PRESSURE_UNITS.has(unit.trim().toLowerCase()) ? pressureText(value) : number(value)
}

export function conditionWords(params: RuleParams, spec?: SourceSpec): string {
  const unit = unitOf(params, spec)
  const number = (value: number) => valueInUnit(value, unit)
  const withUnit = (value: number) => `${number(value)}${unit ? ` ${unit}` : ''}`
  switch (params.condition) {
    case 'above':
      return `is above ${withUnit(params.threshold)}`
    case 'below':
      return `is below ${withUnit(params.threshold)}`
    case 'outside':
      return `is outside ${number(params.low)} to ${withUnit(params.high)}`
    case 'no_data':
      return `sends no data for ${durationWords(params.no_data_seconds)}`
    case 'changed':
      return `changes by more than ${number(params.percent)} % within ${durationWords(params.within_seconds)}`
    case 'equals': {
      const named = spec?.values?.find((v) => v.value === params.equals)
      return named ? named.label : `is ${withUnit(params.equals)}`
    }
  }
}

export function appliesWords(params: RuleParams, runTypes: { value: string; label: string }[] = []): string {
  switch (params.applies) {
    case 'run':
      return 'during a run'
    case 'no_run':
      return 'when no run is going'
    case 'run_types': {
      const names = params.run_types.map((t) => runTypes.find((r) => r.value === t)?.label ?? t)
      return names.length ? `during runs of type ${names.join(' or ')}` : 'during runs of some types'
    }
    default:
      return ''
  }
}

/**
 * The rule as one or two sentences, shown above the Save button so that the
 * person reads back what they built.
 */
export function describeRule(rule: BuilderRule, options?: Pick<RuleOptions, 'sources' | 'run_types'>): string {
  const p = rule.params
  const spec = options?.sources.find((s) => s.key === p.source)
  // A state names itself ("a run is going"); a value is said with its source.
  const state = p.condition === 'equals' && spec?.values?.some((v) => v.value === p.equals)
  let first = state ? `When ${conditionWords(p, spec)}` : `When ${sourceWords(p, spec)} ${conditionWords(p, spec)}`
  // "no data for" already names its time; a hold on top of it is said too.
  if (p.seconds > 0) first += ` for ${durationWords(p.seconds)}`
  const when = appliesWords(p, options?.run_types)
  if (when) first += `, ${when}`
  first += '.'

  const parts: string[] = []
  if (p.condition !== 'no_data' && p.condition !== 'changed' && p.condition !== 'equals' && p.hysteresis > 0) {
    const unit = unitOf(p, spec)
    parts.push(`It clears once the value is back by ${number(p.hysteresis)}${unit ? ` ${unit}` : ''}`
      + (p.clear_seconds > 0 ? ` for ${durationWords(p.clear_seconds)}` : ''))
  } else if (p.clear_seconds > 0) {
    parts.push(`It clears once that has not been so for ${durationWords(p.clear_seconds)}`)
  }
  parts.push(rule.repeat_seconds > 0
    ? `It is said again every ${durationWords(rule.repeat_seconds)} until someone acknowledges it`
    : 'It is said once')
  if (rule.severity === 'critical' && rule.on_critical === 'stop_run') parts.push('It stops the run')
  if (rule.severity === 'critical' && rule.on_critical === 'mark_run') parts.push('It flags the run as bad')
  return `${first} ${parts.join('. ')}.`
}

// ── Building ─────────────────────────────────────────────────────────────────

export function emptyRule(options: RuleOptions, transports: string[]): BuilderRule {
  return {
    type: 'measurement', name: '', enabled: true, severity: 'warning', repeat_seconds: 0,
    on_critical: 'none', transports,
    params: { ...options.defaults, run_types: [] },
  }
}

/** The rule a ready-made template stands for, sent where messages can go. */
export function fromTemplate(template: RuleTemplate, options: RuleOptions, transports: string[]): BuilderRule {
  const rule = emptyRule(options, transports)
  return {
    ...rule,
    name: template.rule.name,
    severity: template.rule.severity,
    repeat_seconds: template.rule.repeat_seconds,
    params: { ...rule.params, ...template.rule.params },
  }
}

/**
 * Change what is watched. The condition is kept where the new source allows
 * it; the unit and what named the old source are not carried over.
 */
export function changeSource(params: RuleParams, spec: SourceSpec): RuleParams {
  const condition = spec.conditions.includes(params.condition) ? params.condition : spec.conditions[0]
  // What names the watched thing is kept only when the source stays the same:
  // a slow-control reading's metric is not a metric for "A stored value", and
  // switching away and back must not leave a device or reading the picker
  // cannot show.
  const same = params.source === spec.key
  const next: RuleParams = {
    ...params, source: spec.key, condition, unit: '',
    metric: (spec.key === 'metric' || spec.key === 'slow_control') && same ? params.metric : '',
    monitor: spec.key === 'current_monitor' ? (params.monitor ?? '') : '',
    board: spec.needs.includes('board') ? params.board : '',
    channel: spec.key === 'channel_rate' ? (params.channel ?? 0) : null,
    path: spec.key === 'disk_free' ? params.path : '',
  }
  if (!(spec.key === 'slow_control' && same)) {
    delete next.device
    delete next.reading
  }
  if (spec.values && condition === 'equals' && !spec.values.some((v) => v.value === next.equals)) {
    next.equals = spec.values[0].value
  }
  if (condition === 'no_data' || condition === 'changed' || condition === 'equals') next.hysteresis = 0
  return next
}

export function changeCondition(params: RuleParams, condition: Condition): RuleParams {
  const next = { ...params, condition }
  if (condition === 'no_data' || condition === 'changed' || condition === 'equals') next.hysteresis = 0
  // A band needs two limits: start it around the limit that was there.
  if (condition === 'outside' && !(next.low < next.high)) {
    next.low = Math.min(params.threshold, 0)
    next.high = Math.max(params.threshold, 1)
  }
  return next
}

/** What keeps this rule from being saved, in sentences; empty when it can be. */
export function ruleProblems(rule: BuilderRule, spec?: SourceSpec): string[] {
  const p = rule.params
  const problems: string[] = []
  const finite = (value: unknown) => typeof value === 'number' && Number.isFinite(value)
  if (!spec) return ['Choose what to watch.']
  if (!spec.conditions.includes(p.condition)) problems.push('Choose a condition.')
  if (p.source === 'metric' && !p.metric.trim()) problems.push('Choose the value to watch.')
  if (p.source === 'metric' && /\s/.test(p.metric.trim())) problems.push('The value name cannot contain spaces.')
  if (p.source === 'slow_control' && !p.metric.trim()) problems.push('Choose the reading.')
  if (p.source === 'current_monitor' && !(p.monitor ?? '').trim()) problems.push('Choose the monitor.')
  if (p.source === 'channel_rate' && !p.board) problems.push('Choose the board of the channel.')
  if (p.source === 'channel_rate' && !(Number.isInteger(p.channel) && (p.channel as number) >= 0)) {
    problems.push('Choose the channel.')
  }
  if ((p.condition === 'above' || p.condition === 'below') && !finite(p.threshold)) problems.push('Give the limit.')
  if (p.condition === 'outside') {
    if (!finite(p.low) || !finite(p.high)) problems.push('Give both limits of the band.')
    else if (!(p.low < p.high)) problems.push('The lower limit must be below the upper.')
    else if (2 * p.hysteresis >= p.high - p.low) problems.push('The margin is wider than the band. The alarm could never clear.')
  }
  if (p.condition === 'changed' && !(finite(p.percent) && p.percent > 0)) {
    problems.push('The change must be above 0 percent.')
  }
  if (p.condition === 'changed' && !(p.within_seconds >= 5)) problems.push('The time of the change must be at least 5 s.')
  if (p.condition === 'no_data' && !(p.no_data_seconds >= 5)) problems.push('The time without data must be at least 5 s.')
  if (!finite(p.hysteresis) || p.hysteresis < 0) problems.push('The margin cannot be negative.')
  if (!(p.seconds >= 0) || !(p.clear_seconds >= 0)) problems.push('A time cannot be negative.')
  if (p.applies === 'run_types' && p.run_types.length === 0) problems.push('Choose at least one run type.')
  if (p.message.length > 500) problems.push('The message is at most 500 characters.')
  if (rule.name.trim().length > 80) problems.push('The name is at most 80 characters.')
  if (rule.repeat_seconds < 0) problems.push('The repeat time cannot be negative.')
  return problems
}

// ── The message ──────────────────────────────────────────────────────────────

/** Fill {value}, {run} … ; a name that is not a field stays as it was typed. */
export function renderMessage(template: string, fields: Record<string, string | number | null | undefined>): string {
  return template.replace(/\{([a-z_]+)\}/g, (whole, key: string) => {
    const value = fields[key]
    return value === null || value === undefined ? whole : String(value)
  })
}

/** Names in braces that are not fields: most likely typing mistakes. */
export function unknownFields(template: string, known: string[]): string[] {
  const found = new Set<string>()
  const pattern = /\{([^{}]*)\}/g
  let match: RegExpExecArray | null
  while ((match = pattern.exec(template)) !== null) {
    if (!known.includes(match[1])) found.add(match[1])
  }
  return Array.from(found)
}

/** The message as it would read for an example value, for the builder. */
export function exampleMessage(rule: BuilderRule, spec?: SourceSpec): string {
  const p = rule.params
  const unit = unitOf(p, spec)
  const example = p.condition === 'below' ? p.threshold * 0.5
    : p.condition === 'outside' ? p.high + (p.high - p.low) * 0.1
      : p.condition === 'equals' ? p.equals : p.threshold * 1.5 || 1
  const value = p.condition === 'no_data' ? durationWords(p.no_data_seconds)
    : spec?.values?.find((v) => v.value === example)?.label ?? number(example)
  if (!p.message.trim()) {
    const what = sourceWords(p, spec)
    const subject = what.charAt(0).toUpperCase() + what.slice(1)
    if (p.condition === 'no_data') return `${subject} has sent no data for ${value}`
    if (spec?.values) return `${subject}: ${value}`
    return `${subject} is ${value}${unit ? ` ${unit}` : ''}, ${conditionWords(p, spec).replace(/^is /, '')}`
  }
  return renderMessage(p.message, {
    value, unit, run: 123, name: rule.name || 'this rule', source: sourceWords(p, spec),
    condition: conditionWords(p, spec).replace(/^is /, ''), severity: rule.severity,
    duration: durationWords(p.seconds),
  })
}

// ── The preview ──────────────────────────────────────────────────────────────

export function previewWords(preview: RulePreview | null): string {
  if (!preview) return ''
  if (!preview.available) return preview.reason ?? 'This rule cannot be tested on past data.'
  const hours = preview.hours ?? 24
  const period = hours === 24 ? 'the last 24 hours' : hours % 24 === 0 ? `the last ${hours / 24} days` : `the last ${hours} hours`
  if (preview.points === 0) {
    return `No data for this value in ${period}. The rule cannot be tested.`
  }
  const fired = preview.fired ?? 0
  const times = fired === 0 ? 'would not have fired' : fired === 1 ? 'would have fired once' : `would have fired ${fired} times`
  return `With ${period} of data this rule ${times}`
    + (preview.active_at_end ? ', and its alarm would be on now.' : '.')
}

/** Whether a preview count deserves a second look before saving. */
export function previewVerdict(preview: RulePreview | null): 'none' | 'quiet' | 'fine' | 'noisy' {
  if (!preview || !preview.available || preview.points === 0) return 'none'
  const fired = preview.fired ?? 0
  const perDay = fired / Math.max(1, (preview.hours ?? 24) / 24)
  if (fired === 0) return 'quiet'
  return perDay > 10 ? 'noisy' : 'fine'
}

// ── Alarms ───────────────────────────────────────────────────────────────────

export function clockTime(epoch: number | null | undefined, reference?: number | null): string {
  if (epoch === null || epoch === undefined) return ''
  // In the installation's time zone and date format (lib/datetime).
  const when = new Date(epoch * 1000)
  const time = formatTime(when, { seconds: false, browser: 'iso' })
  const day = (d: Date) => { const p = clockParts(d); return `${p.year}-${p.month}-${p.day}` }
  const base = reference === null || reference === undefined ? new Date() : new Date(reference * 1000)
  if (day(base) === day(when)) return time
  return formatDateTime(when, { browser: 'iso' })
}

/** 'started 14:02, acknowledged by ana at 14:05, cleared 14:09'. */
export function alarmStory(alarm: Alarm, now: number): string {
  const parts = [`started ${clockTime(alarm.started_at, now)}`]
  if (alarm.acknowledged_by) {
    parts.push(`acknowledged by ${alarm.acknowledged_by} at ${clockTime(alarm.acknowledged_at, alarm.started_at)}`)
  }
  if (alarm.cleared_at !== null && alarm.cleared_at !== undefined) {
    parts.push(`cleared ${clockTime(alarm.cleared_at, alarm.started_at)}`
      + (alarm.clear_reason ? ` (${alarm.clear_reason})` : ''))
    if (!alarm.acknowledged_by) parts.push('not acknowledged')
  }
  return parts.join(', ')
}

export function alarmDuration(alarm: Alarm, now: number): string {
  const end = alarm.cleared_at ?? now
  return durationWords(Math.max(0, end - alarm.started_at))
}

export function headerSummary(alarms: Alarm[]): string {
  if (alarms.length === 0) return 'No active alarm'
  const waiting = alarms.filter((a) => a.state === 'active').length
  const count = `${alarms.length} active alarm${alarms.length === 1 ? '' : 's'}`
  if (waiting === 0) return `${count}, all acknowledged`
  return waiting === alarms.length ? count : `${count}, ${waiting} not acknowledged`
}

/** 'Muted by oleg until 15:30 (changing the target)'. */
export function muteWords(mute: MuteState | null | undefined, now: number): string {
  if (!mute) return ''
  let until = 'until someone switches them back on'
  if (mute.until_run_end) until = mute.run_number !== null ? `until run ${mute.run_number} ends` : 'until the run ends'
  else if (mute.until !== null) {
    const left = Math.max(0, mute.until - now)
    until = `until ${clockTime(mute.until, now)} (${left < 90 ? 'a minute' : durationWords(Math.round(left / 60) * 60)} left)`
  }
  return `Messages muted by ${mute.by} ${until}${mute.reason ? `: ${mute.reason}` : ''}`
}

export type TransportState = 'ok' | 'failing' | 'off' | 'idle'

/** How a transport is shown on the Alerts page. */
export function transportState(health: TransportHealth | undefined, ready: boolean | undefined): TransportState {
  if (!ready) return 'off'
  if (health?.failing) return 'failing'
  return health?.last_success_at ? 'ok' : 'idle'
}

export function transportWords(state: TransportState, health: TransportHealth | undefined): string {
  if (state === 'off') return 'Off or not set up'
  if (state === 'failing') {
    const n = health?.failures ?? 0
    return `Failed ${n} time${n === 1 ? '' : 's'} in a row${health?.last_error ? `: ${health.last_error}` : ''}`
  }
  if (state === 'idle') {
    return health?.failures ? `The last message failed${health.last_error ? `: ${health.last_error}` : ''}` : 'Ready, nothing sent yet'
  }
  return health?.failures ? `The last message failed${health.last_error ? `: ${health.last_error}` : ''}` : 'Working'
}

/**
 * The alarms to ring for in the open page: critical, not yet acknowledged,
 * and not rung for before (`known` holds the ids already announced).
 */
export function alarmsToAnnounce(alarms: Alarm[], known: ReadonlySet<string>): Alarm[] {
  return alarms.filter((a) => a.severity === 'critical' && a.state === 'active' && !known.has(a.id))
}

// ── Routing ──────────────────────────────────────────────────────────────────

export interface QuietHours { enabled: boolean; start: string; end: string; except_critical: boolean }

function minutes(text: string): number | null {
  const match = /^(\d{1,2}):(\d{2})$/.exec(text.trim())
  if (!match) return null
  const hours = Number(match[1]), mins = Number(match[2])
  return hours <= 23 && mins <= 59 ? hours * 60 + mins : null
}

/** Whether a time of day lies in the quiet period (which may pass midnight). */
export function inQuietHours(quiet: QuietHours, when: Date): boolean {
  if (!quiet.enabled) return false
  const start = minutes(quiet.start), end = minutes(quiet.end)
  if (start === null || end === null || start === end) return false
  const now = when.getHours() * 60 + when.getMinutes()
  return start < end ? now >= start && now < end : now >= start || now < end
}

export function quietWords(quiet: QuietHours): string {
  if (!quiet.enabled) return 'No quiet hours'
  return `Quiet from ${quiet.start} to ${quiet.end}`
    + (quiet.except_critical ? ', except for critical alarms' : ', critical alarms included')
}

/** Addresses typed on one line, as a list; and the ones that are not addresses. */
export function parseAddresses(text: string): { addresses: string[]; wrong: string[] } {
  const addresses: string[] = []
  const wrong: string[] = []
  for (const part of text.split(/[\s,;]+/)) {
    if (!part) continue
    if (/^[^@\s<>,;:"\\]+@[^@\s<>,;:"\\]+\.[^@\s<>,;:"\\]+$/.test(part)) {
      if (!addresses.includes(part)) addresses.push(part)
    } else wrong.push(part)
  }
  return { addresses, wrong }
}

/** Why a webhook address cannot be used, or null. Only http and https are sent to. */
export function webhookUrlProblem(url: string): string | null {
  const text = url.trim()
  if (!text) return 'Give the address the alarms are posted to.'
  if (/\s/.test(text)) return 'The address cannot contain spaces.'
  if (!/^https?:\/\//i.test(text)) return 'The address has to start with http:// or https://.'
  try {
    if (!new URL(text).hostname) return 'The address names no server.'
  } catch {
    return 'This is not a web address.'
  }
  return null
}

/** "Now 6.0e-3 mbar": the watched value as it is now, or '' when not known. */
export function currentValueText(alarm: Pick<Alarm, 'current_value' | 'current_unit' | 'state'>): string {
  if (alarm.state === 'cleared' || alarm.current_value === null || alarm.current_value === undefined) return ''
  const unit = (alarm.current_unit ?? '').trim()
  const shown = typeof alarm.current_value === 'number' ? valueInUnit(alarm.current_value, unit) : String(alarm.current_value)
  return `Now ${shown}${unit ? ` ${unit}` : ''}`
}

/** What to say when saving a destination sent rules that reached nobody to it
 *  (the server answers `routed`: their names); null when nothing changed. */
export function routedNote(result: unknown): string | null {
  const routed = (result as { routed?: unknown } | null | undefined)?.routed
  if (!Array.isArray(routed) || routed.length === 0) return null
  const names = routed.filter((n): n is string => typeof n === 'string')
  if (!names.length) return null
  return names.length === 1 ? `"${names[0]}" now goes here too.` : `${names.length} rules that reached nobody now go here too.`
}
