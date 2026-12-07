import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { setTimeDisplay } from '@/lib/datetime'

// These check the words around a time, written year-month-day 24 h; with no
// format chosen a page uses the browser's own conventions (datetime.test.ts).
beforeAll(() => setTimeDisplay({ timeZone: 'browser', dateFormat: 'iso' }))
afterAll(() => setTimeDisplay(null))
import {
  alarmDuration, alarmStory, alarmsToAnnounce, appliesWords, changeCondition, changeSource, clockTime,
  conditionWords, describeRule, durationWords, emptyRule, exampleMessage, fromTemplate, headerSummary,
  inQuietHours, joinDuration, muteWords, parseAddresses, previewVerdict, previewWords, quietWords,
  renderMessage, ruleProblems, severityRank, sourceWords, splitDuration, transportState, transportWords,
  unknownFields, webhookUrlProblem, worstSeverity,
  type Alarm, type BuilderRule, type RuleOptions, type RuleParams, type SourceSpec, type TransportHealth,
} from '@/lib/alarm-rules'

const DEFAULTS: RuleParams = {
  source: 'metric', metric: '', board: '', channel: null, rate: 'event_rate', measure: 'percent', path: '',
  condition: 'above', threshold: 0, low: 0, high: 0, no_data_seconds: 300, percent: 20, within_seconds: 60,
  equals: 0, seconds: 60, hysteresis: 0, clear_seconds: 0, applies: 'always', run_types: [], message: '',
  unit: '', poll_seconds: 10,
}

const ALL = ['above', 'below', 'outside', 'no_data', 'changed', 'equals'] as const
const SOURCES: SourceSpec[] = [
  { key: 'metric', label: 'A monitored value', description: '', needs: ['metric'], unit: '', history: true, conditions: [...ALL] },
  { key: 'board_rate', label: 'Counting rate of a board', description: '', needs: ['board', 'rate'], unit: 'counts/s', history: false, conditions: ['above', 'below', 'outside', 'changed', 'equals'] },
  { key: 'channel_rate', label: 'Counting rate of a channel', description: '', needs: ['board', 'channel', 'rate'], unit: 'counts/s', history: false, conditions: ['above', 'below', 'outside', 'changed', 'equals'] },
  { key: 'beam_current', label: 'Beam current', description: '', needs: [], unit: 'µA', history: true, conditions: [...ALL] },
  { key: 'run_state', label: 'Run state', description: '', needs: [], unit: '', history: true, conditions: ['equals'],
    values: [{ value: 1, label: 'a run is going' }, { value: 0, label: 'no run is going' }] },
  { key: 'run_duration', label: 'Length of the current run', description: '', needs: [], unit: 'min', history: true, conditions: ['above'] },
  { key: 'disk_free', label: 'Free disk space', description: '', needs: ['measure', 'path'], unit: '%', history: false, conditions: ['below', 'above', 'changed'] },
  { key: 'board_link', label: 'Boards not connected', description: '', needs: ['board'], unit: 'board(s)', history: false, conditions: ['above', 'equals'] },
]
const OPTIONS: RuleOptions = {
  sources: SOURCES, conditions: [...ALL], severities: ['info', 'warning', 'critical'],
  applies: ['always', 'run', 'no_run', 'run_types'], on_critical: ['none', 'mark_run', 'stop_run'],
  rates: ['event_rate', 'pileup_rate', 'lost_rate', 'satu_rate'],
  transports: [{ key: 'telegram', label: 'Telegram' }, { key: 'email', label: 'E-mail' }],
  defaults: DEFAULTS, message_fields: [{ key: 'value', meaning: 'the value now' }],
  templates: [{
    key: 'no_beam', title: 'No beam current during a run', description: '',
    rule: { name: 'No beam', severity: 'warning', repeat_seconds: 600,
            params: { source: 'beam_current', condition: 'below', threshold: 0.1, seconds: 120,
                      hysteresis: 0.05, clear_seconds: 10, applies: 'run',
                      message: 'The beam current is {value} µA during run {run}.' } },
  }],
  boards: [{ id: '0', name: 'V1730', channels: 16 }],
  run_types: [{ value: 'longrun', label: 'Long run' }, { value: 'background', label: 'Background' }],
}
const spec = (key: string) => SOURCES.find((s) => s.key === key)!

function rule(params: Partial<RuleParams> = {}, more: Partial<BuilderRule> = {}): BuilderRule {
  return {
    type: 'measurement', name: 'Pressure', enabled: true, severity: 'warning', repeat_seconds: 0,
    on_critical: 'none', transports: ['email'],
    params: { ...DEFAULTS, metric: 'lab.pressure', threshold: 5, unit: 'mbar', ...params }, ...more,
  }
}

function alarm(more: Partial<Alarm> = {}): Alarm {
  return {
    id: 'a1', rule_id: 'r1', rule_type: 'measurement', rule_name: 'Pressure', subject: '', severity: 'critical',
    title: 'Pressure', lines: [], value: 9, run_number: 42, state: 'active', started_at: 0,
    acknowledged_at: null, acknowledged_by: null, comment: '', cleared_at: null, clear_reason: '',
    last_notified_at: null, notifications: 1, logbook_entry: null, action: '', ...more,
  }
}

/** A local time on a fixed day, as epoch seconds. */
const at = (hours: number, minutes = 0, day = 14) => new Date(2026, 2, day, hours, minutes).getTime() / 1000

describe('durations', () => {
  it('are shown in the largest unit that gives a whole number', () => {
    expect(splitDuration(45)).toEqual({ value: 45, unit: 's' })
    expect(splitDuration(120)).toEqual({ value: 2, unit: 'min' })
    expect(splitDuration(7200)).toEqual({ value: 2, unit: 'h' })
    expect(splitDuration(90)).toEqual({ value: 90, unit: 's' })
    expect(splitDuration(0)).toEqual({ value: 0, unit: 's' })
    expect(splitDuration(Number.NaN)).toEqual({ value: 0, unit: 's' })
  })
  it('and put back together as seconds', () => {
    expect(joinDuration(2, 'min')).toBe(120)
    expect(joinDuration(1.5, 'h')).toBe(5400)
    expect(joinDuration(-3, 's')).toBe(0)
    expect(joinDuration(Number.NaN, 'min')).toBe(0)
    for (const seconds of [0, 30, 60, 600, 3600, 86400]) {
      const { value, unit } = splitDuration(seconds)
      expect(joinDuration(value, unit)).toBe(seconds)
    }
  })
  it('read as words', () => {
    expect(durationWords(1)).toBe('1 second')
    expect(durationWords(45)).toBe('45 seconds')
    expect(durationWords(60)).toBe('1 minute')
    expect(durationWords(120)).toBe('2 minutes')
    expect(durationWords(90)).toBe('1 min 30 s')
    expect(durationWords(3600)).toBe('1 hour')
    expect(durationWords(5400)).toBe('1 h 30 min')
    expect(durationWords(86400)).toBe('1 day')
    expect(durationWords(90000)).toBe('1 d 1 h')
  })
})

describe('a rule in words', () => {
  it('names what is watched', () => {
    expect(sourceWords(rule().params)).toBe('lab.pressure')
    expect(sourceWords(rule({ source: 'board_rate', board: '' }).params)).toBe('the total rate of events')
    expect(sourceWords(rule({ source: 'board_rate', board: '2', rate: 'pileup_rate' }).params))
      .toBe('the rate of pile-ups of board 2')
    expect(sourceWords(rule({ source: 'channel_rate', board: '0', channel: 3 }).params))
      .toBe('the rate of events of board 0 channel 3')
    expect(sourceWords(rule({ source: 'disk_free', path: 'D:\\data' }).params)).toBe('the free space on D:\\data')
    expect(sourceWords(rule({ source: 'beam_current' }).params)).toBe('the beam current')
  })
  it('says each condition with its unit', () => {
    expect(conditionWords(rule().params)).toBe('is above 5 mbar')
    expect(conditionWords(rule({ condition: 'below', threshold: 0.5, unit: '' }).params, spec('beam_current')))
      .toBe('is below 0.5 µA')
    expect(conditionWords(rule({ condition: 'outside', low: 1, high: 2 }).params)).toBe('is outside 1 to 2 mbar')
    expect(conditionWords(rule({ condition: 'no_data', no_data_seconds: 300 }).params)).toBe('sends no data for 5 minutes')
    expect(conditionWords(rule({ condition: 'changed', percent: 20, within_seconds: 60 }).params))
      .toBe('changes by more than 20 % within 1 minute')
    expect(conditionWords(rule({ source: 'run_state', condition: 'equals', equals: 0, unit: '' }).params, spec('run_state')))
      .toBe('no run is going')
    expect(conditionWords(rule({ source: 'disk_free', condition: 'below', threshold: 10, unit: '', measure: 'gigabytes' }).params))
      .toBe('is below 10 GB')
  })
  it('says when it applies', () => {
    expect(appliesWords(rule().params)).toBe('')
    expect(appliesWords(rule({ applies: 'run' }).params)).toBe('during a run')
    expect(appliesWords(rule({ applies: 'no_run' }).params)).toBe('when no run is going')
    expect(appliesWords(rule({ applies: 'run_types', run_types: ['longrun', 'x'] }).params, OPTIONS.run_types))
      .toBe('during runs of type Long run or x')
  })
  it('reads back as a whole', () => {
    expect(describeRule(rule({ seconds: 120, applies: 'run' }), OPTIONS))
      .toBe('When lab.pressure is above 5 mbar for 2 minutes, during a run. It is said once.')
    expect(describeRule(rule({ seconds: 0, hysteresis: 1, clear_seconds: 30 },
      { severity: 'critical', repeat_seconds: 600, on_critical: 'stop_run' }), OPTIONS))
      .toBe('When lab.pressure is above 5 mbar. It clears once the value is back by 1 mbar for 30 seconds. '
        + 'It is said again every 10 minutes until someone acknowledges it. It stops the run.')
    expect(describeRule(rule({ source: 'run_state', condition: 'equals', equals: 1, seconds: 30, unit: '' }), OPTIONS))
      .toBe('When a run is going for 30 seconds. It is said once.')
    expect(describeRule(rule({ condition: 'no_data', no_data_seconds: 600, seconds: 0, clear_seconds: 60 }), OPTIONS))
      .toBe('When lab.pressure sends no data for 10 minutes. It clears once that has not been so for 1 minute. It is said once.')
  })
  it('a warning never stops the run, whatever the rule still carries', () => {
    expect(describeRule(rule({}, { severity: 'warning', on_critical: 'stop_run' }), OPTIONS)).not.toContain('stops')
    expect(describeRule(rule({}, { severity: 'critical', on_critical: 'mark_run' }), OPTIONS)).toContain('flags the run as bad')
  })
})

describe('building a rule', () => {
  it('starts from the defaults, sent where messages can go', () => {
    const fresh = emptyRule(OPTIONS, ['email'])
    expect(fresh.params).toEqual(DEFAULTS)
    expect(fresh.transports).toEqual(['email'])
    expect(fresh.severity).toBe('warning')
    expect(fresh.params.run_types).not.toBe(DEFAULTS.run_types)
  })
  it('a template is a whole rule', () => {
    const made = fromTemplate(OPTIONS.templates[0], OPTIONS, ['telegram', 'email'])
    expect(made.name).toBe('No beam')
    expect(made.repeat_seconds).toBe(600)
    expect(made.params.source).toBe('beam_current')
    expect(made.params.applies).toBe('run')
    expect(made.params.poll_seconds).toBe(10)
    expect(ruleProblems(made, spec('beam_current'))).toEqual([])
  })
  it('changing the source keeps the condition where it still makes sense', () => {
    const before = rule({ condition: 'below', threshold: 3, hysteresis: 1 }).params
    const beam = changeSource(before, spec('beam_current'))
    expect(beam.condition).toBe('below')
    expect(beam.threshold).toBe(3)
    expect(beam.metric).toBe('')
    expect(beam.unit).toBe('')
    const state = changeSource(before, spec('run_state'))
    expect(state.condition).toBe('equals')
    expect(state.equals).toBe(0)          // 0 is one of its states: kept
    expect(changeSource({ ...before, equals: 7 }, spec('run_state')).equals).toBe(1)
    expect(state.hysteresis).toBe(0)
    const channel = changeSource(before, spec('channel_rate'))
    expect(channel.channel).toBe(0)
    expect(changeSource(channel, spec('board_rate')).channel).toBeNull()
  })
  it('changing the condition drops a margin that means nothing and opens a band', () => {
    expect(changeCondition(rule({ hysteresis: 2 }).params, 'no_data').hysteresis).toBe(0)
    const band = changeCondition(rule({ threshold: 5, low: 0, high: 0 }).params, 'outside')
    expect(band.low).toBeLessThan(band.high)
    const kept = changeCondition(rule({ low: 1, high: 2 }).params, 'outside')
    expect([kept.low, kept.high]).toEqual([1, 2])
  })
  it('says what is missing before the server has to', () => {
    expect(ruleProblems(rule(), spec('metric'))).toEqual([])
    expect(ruleProblems(rule(), undefined)).toEqual(['Choose what to watch.'])
    expect(ruleProblems(rule({ metric: ' ' }), spec('metric'))).toEqual(['Choose the value to watch.'])
    expect(ruleProblems(rule({ metric: 'a b' }), spec('metric'))).toEqual(['The value name cannot contain spaces.'])
    expect(ruleProblems(rule({ threshold: Number.NaN }), spec('metric'))).toEqual(['Give the limit.'])
    expect(ruleProblems(rule({ condition: 'outside', low: 2, high: 1 }), spec('metric')))
      .toEqual(['The lower limit must be below the upper.'])
    expect(ruleProblems(rule({ condition: 'outside', low: 1, high: 2, hysteresis: 0.5 }), spec('metric')))
      .toEqual(['The margin is wider than the band. The alarm could never clear.'])
    expect(ruleProblems(rule({ condition: 'changed', percent: 0 }), spec('metric')))
      .toEqual(['The change must be above 0 percent.'])
    expect(ruleProblems(rule({ condition: 'no_data', no_data_seconds: 1 }), spec('metric')))
      .toEqual(['The time without data must be at least 5 s.'])
    expect(ruleProblems(rule({ applies: 'run_types' }), spec('metric'))).toEqual(['Choose at least one run type.'])
    expect(ruleProblems(rule({ hysteresis: -1 }), spec('metric'))).toEqual(['The margin cannot be negative.'])
    expect(ruleProblems(rule({ source: 'channel_rate', board: '', channel: null }), spec('channel_rate')))
      .toEqual(['Choose the board of the channel.', 'Choose the channel.'])
    expect(ruleProblems(rule({ source: 'run_state', condition: 'above' }), spec('run_state')))
      .toContain('Choose a condition.')
    expect(ruleProblems(rule({ message: 'x'.repeat(501) }), spec('metric'))).toEqual(['The message is at most 500 characters.'])
    expect(ruleProblems(rule({}, { name: 'n'.repeat(81) }), spec('metric'))).toEqual(['The name is at most 80 characters.'])
  })
})

describe('the message', () => {
  it('fills the fields and leaves what is not a field as it was typed', () => {
    expect(renderMessage('{name}: {value} {unit} in run {run} {nope} {', { name: 'P', value: 7, unit: 'mbar', run: 42 }))
      .toBe('P: 7 mbar in run 42 {nope} {')
    expect(renderMessage('{value}', { value: null })).toBe('{value}')
    expect(renderMessage('{value.constructor}', { value: 1 })).toBe('{value.constructor}')
  })
  it('points out names that are not fields', () => {
    expect(unknownFields('{value} {vlaue} {run} {Run}', ['value', 'run'])).toEqual(['vlaue', 'Run'])
    expect(unknownFields('nothing here', ['value'])).toEqual([])
  })
  it('is shown with an example value', () => {
    expect(exampleMessage(rule({ message: 'Pressure at {value} {unit} in run {run} ({severity})' }), spec('metric')))
      .toBe('Pressure at 7.5 mbar in run 123 (warning)')
    expect(exampleMessage(rule({ condition: 'below', threshold: 2 }), spec('metric')))
      .toBe('Lab.pressure is 1 mbar, below 2 mbar')
    expect(exampleMessage(rule({ condition: 'no_data', no_data_seconds: 300 }), spec('metric')))
      .toBe('Lab.pressure has sent no data for 5 minutes')
    expect(exampleMessage(rule({ source: 'run_state', condition: 'equals', equals: 0, unit: '' }), spec('run_state')))
      .toBe('The run: no run is going')
  })
})

describe('the preview', () => {
  it('says how often the rule would have fired', () => {
    expect(previewWords(null)).toBe('')
    expect(previewWords({ available: true, fired: 0, hours: 24, points: 900 }))
      .toBe('With the last 24 hours of data this rule would not have fired.')
    expect(previewWords({ available: true, fired: 1, hours: 24, points: 900 }))
      .toBe('With the last 24 hours of data this rule would have fired once.')
    expect(previewWords({ available: true, fired: 7, hours: 24, points: 900, active_at_end: true }))
      .toBe('With the last 24 hours of data this rule would have fired 7 times, and its alarm would be on now.')
    expect(previewWords({ available: true, fired: 2, hours: 72, points: null }))
      .toBe('With the last 3 days of data this rule would have fired 2 times.')
  })
  it('says when there is no past to try it on', () => {
    expect(previewWords({ available: false, reason: 'No history is kept for this.' })).toBe('No history is kept for this.')
    expect(previewWords({ available: true, fired: 0, hours: 24, points: 0 }))
      .toBe('No data for this value in the last 24 hours. The rule cannot be tested.')
  })
  it('and whether the count deserves a second look', () => {
    expect(previewVerdict(null)).toBe('none')
    expect(previewVerdict({ available: false })).toBe('none')
    expect(previewVerdict({ available: true, fired: 0, hours: 24, points: 0 })).toBe('none')
    expect(previewVerdict({ available: true, fired: 0, hours: 24, points: 10 })).toBe('quiet')
    expect(previewVerdict({ available: true, fired: 3, hours: 24, points: 10 })).toBe('fine')
    expect(previewVerdict({ available: true, fired: 40, hours: 24, points: 10 })).toBe('noisy')
    expect(previewVerdict({ available: true, fired: 40, hours: 168, points: 10 })).toBe('fine')
  })
})

describe('alarms', () => {
  it('are ranked by severity', () => {
    expect(severityRank('critical')).toBeLessThan(severityRank('warning'))
    expect(severityRank('warning')).toBeLessThan(severityRank('info'))
    expect(worstSeverity([])).toBeNull()
    expect(worstSeverity([alarm({ severity: 'info' }), alarm({ severity: 'warning' })])).toBe('warning')
    expect(worstSeverity([alarm({ severity: 'warning' }), alarm({ severity: 'critical' })])).toBe('critical')
  })
  it('tell their story in one line', () => {
    const now = at(15)
    expect(alarmStory(alarm({ started_at: at(14, 2) }), now)).toBe('started 14:02')
    expect(alarmStory(alarm({ started_at: at(14, 2), acknowledged_by: 'ana', acknowledged_at: at(14, 5),
                              state: 'acknowledged' }), now))
      .toBe('started 14:02, acknowledged by ana at 14:05')
    expect(alarmStory(alarm({ started_at: at(14, 2), acknowledged_by: 'ana', acknowledged_at: at(14, 5),
                              cleared_at: at(14, 9), state: 'cleared' }), now))
      .toBe('started 14:02, acknowledged by ana at 14:05, cleared 14:09')
    expect(alarmStory(alarm({ started_at: at(14, 2), cleared_at: at(14, 9), state: 'cleared',
                              clear_reason: 'the run ended' }), now))
      .toBe('started 14:02, cleared 14:09 (the run ended), not acknowledged')
  })
  it('carry the date once it is not today', () => {
    expect(clockTime(at(23, 50, 13), at(15))).toBe('2026-03-13 23:50')
    expect(clockTime(at(9, 5), at(15))).toBe('09:05')
    expect(clockTime(null)).toBe('')
    expect(alarmStory(alarm({ started_at: at(23, 50, 13), cleared_at: at(0, 10), state: 'cleared' }), at(15)))
      .toBe('started 2026-03-13 23:50, cleared 2026-03-14 00:10, not acknowledged')
  })
  it('say how long they have been on', () => {
    expect(alarmDuration(alarm({ started_at: 1000 }), 1000 + 420)).toBe('7 minutes')
    expect(alarmDuration(alarm({ started_at: 1000, cleared_at: 1060 }), 99999)).toBe('1 minute')
  })
  it('are summed up for the header', () => {
    expect(headerSummary([])).toBe('No active alarm')
    expect(headerSummary([alarm()])).toBe('1 active alarm')
    expect(headerSummary([alarm(), alarm({ id: 'a2', state: 'acknowledged' })])).toBe('2 active alarms, 1 not acknowledged')
    expect(headerSummary([alarm({ state: 'acknowledged' })])).toBe('1 active alarm, all acknowledged')
  })
  it('ring once, and only for what is critical and not yet taken', () => {
    const alarms = [alarm({ id: 'c1' }), alarm({ id: 'w1', severity: 'warning' }),
                    alarm({ id: 'c2', state: 'acknowledged' }), alarm({ id: 'c3' })]
    expect(alarmsToAnnounce(alarms, new Set()).map((a) => a.id)).toEqual(['c1', 'c3'])
    expect(alarmsToAnnounce(alarms, new Set(['c1'])).map((a) => a.id)).toEqual(['c3'])
    expect(alarmsToAnnounce(alarms, new Set(['c1', 'c3']))).toEqual([])
  })
})

describe('the mute', () => {
  it('says who, until when and why', () => {
    const now = at(14, 30)
    expect(muteWords(null, now)).toBe('')
    expect(muteWords({ by: 'oleg', at: now, until: at(15, 30), until_run_end: false, run_number: null,
                       reason: 'changing the target' }, now))
      .toBe('Messages muted by oleg until 15:30 (1 hour left): changing the target')
    expect(muteWords({ by: 'oleg', at: now, until: at(14, 31), until_run_end: false, run_number: null, reason: '' }, now))
      .toBe('Messages muted by oleg until 14:31 (a minute left)')
    expect(muteWords({ by: 'ana', at: now, until: null, until_run_end: true, run_number: 42, reason: '' }, now))
      .toBe('Messages muted by ana until run 42 ends')
  })
})

describe('transports', () => {
  const health = (more: Partial<TransportHealth> = {}): TransportHealth => ({
    failures: 0, failing: false, last_error: '', last_failure_at: null, last_success_at: null,
    total_failures: 0, sent_last_hour: 0, suppressed: 0, waiting: 0, ...more,
  })
  it('are off, idle, working or failing', () => {
    expect(transportState(health(), false)).toBe('off')
    expect(transportState(undefined, undefined)).toBe('off')
    expect(transportState(health(), true)).toBe('idle')
    expect(transportState(health({ last_success_at: 5 }), true)).toBe('ok')
    expect(transportState(health({ failing: true, failures: 3, last_success_at: 5 }), true)).toBe('failing')
    // Switched off wins: a transport nobody uses is not a problem.
    expect(transportState(health({ failing: true, failures: 3 }), false)).toBe('off')
  })
  it('say why in words', () => {
    expect(transportWords('off', health())).toBe('Off or not set up')
    expect(transportWords('idle', health())).toBe('Ready, nothing sent yet')
    expect(transportWords('ok', health({ last_success_at: 5 }))).toBe('Working')
    expect(transportWords('ok', health({ failures: 1, last_error: 'Chat answered 500' })))
      .toBe('The last message failed: Chat answered 500')
    expect(transportWords('failing', health({ failures: 4, last_error: 'the mail server refused the password' })))
      .toBe('Failed 4 times in a row: the mail server refused the password')
  })
})

describe('routing', () => {
  const quiet = { enabled: true, start: '22:00', end: '07:00', except_critical: true }
  const clock = (hours: number, minutes = 0) => new Date(2026, 2, 14, hours, minutes)
  it('quiet hours can pass midnight', () => {
    expect(inQuietHours(quiet, clock(23))).toBe(true)
    expect(inQuietHours(quiet, clock(3))).toBe(true)
    expect(inQuietHours(quiet, clock(6, 59))).toBe(true)
    expect(inQuietHours(quiet, clock(7))).toBe(false)
    expect(inQuietHours(quiet, clock(12))).toBe(false)
    expect(inQuietHours({ ...quiet, start: '12:00', end: '13:00' }, clock(12, 30))).toBe(true)
    expect(inQuietHours({ ...quiet, start: '12:00', end: '13:00' }, clock(13))).toBe(false)
  })
  it('and are nothing when switched off, empty or unreadable', () => {
    expect(inQuietHours({ ...quiet, enabled: false }, clock(23))).toBe(false)
    expect(inQuietHours({ ...quiet, start: '08:00', end: '08:00' }, clock(8))).toBe(false)
    expect(inQuietHours({ ...quiet, start: 'late' }, clock(23))).toBe(false)
    expect(inQuietHours({ ...quiet, start: '25:00' }, clock(23))).toBe(false)
  })
  it('read as a sentence', () => {
    expect(quietWords({ ...quiet, enabled: false })).toBe('No quiet hours')
    expect(quietWords(quiet)).toBe('Quiet from 22:00 to 07:00, except for critical alarms')
    expect(quietWords({ ...quiet, except_critical: false })).toBe('Quiet from 22:00 to 07:00, critical alarms included')
  })
  it('addresses typed on one line become a list', () => {
    expect(parseAddresses('a@lab.example, b@lab.example;c@lab.example\n a@lab.example'))
      .toEqual({ addresses: ['a@lab.example', 'b@lab.example', 'c@lab.example'], wrong: [] })
    expect(parseAddresses('a@lab.example, shift, x@y')).toEqual({ addresses: ['a@lab.example'], wrong: ['shift', 'x@y'] })
    expect(parseAddresses('  ')).toEqual({ addresses: [], wrong: [] })
  })
  it('a webhook goes to http or https and nowhere else', () => {
    expect(webhookUrlProblem('https://hooks.example.org/services/T0/B0/x')).toBeNull()
    expect(webhookUrlProblem(' http://127.0.0.1:8080/hook ')).toBeNull()
    expect(webhookUrlProblem('')).toBe('Give the address the alarms are posted to.')
    for (const url of ['file:///etc/passwd', 'ftp://example.org', 'javascript:alert(1)', 'example.org/hook']) {
      expect(webhookUrlProblem(url)).toBe('The address has to start with http:// or https://.')
    }
    expect(webhookUrlProblem('https://exa mple.org')).toBe('The address cannot contain spaces.')
    expect(webhookUrlProblem('https://')).not.toBeNull()
  })
})
