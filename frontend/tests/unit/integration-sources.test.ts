import { describe, expect, it } from 'vitest'
import { lastActionText, modelText } from '@/lib/slow-control'
import { changeSource, ruleProblems, sourceNames, sourceWords, type BuilderRule, type RuleParams, type SourceSpec } from '@/lib/alarm-rules'

const NOW = Date.parse('2026-12-07T12:00:00Z')

describe('slow control card', () => {
  it('says the last command quietly, and when it failed', () => {
    const at = NOW / 1000 - 180
    expect(lastActionText({ action: 'start', label: 'Start', by: 'olek', at, ok: true }, NOW)).toBe('Start by olek 3 min ago')
    expect(lastActionText({ action: 'stop', label: 'Stop', by: 'ana', at: NOW / 1000 - 12, ok: false }, NOW))
      .toBe('Stop by ana 12 s ago: failed')
    expect(lastActionText({ action: 'start', label: 'Start', by: 'maria', at: NOW / 1000 - 120, ok: false,
                            message: 'Turbo refused: not possible now.' }, NOW))
      .toBe('Start by maria 2 min ago: failed (not possible now)')
    expect(lastActionText(null, NOW)).toBe('')
  })

  it('names the device by the model it answered with', () => {
    expect(modelText({ info: { model: 'TPG 366', firmware: '010100' }, driver: 'pfeiffer_tpg36x' })).toBe('TPG 366 (fw 010100)')
    expect(modelText({ info: {}, driver_label: 'Edwards nXDS', driver: 'edwards_nxds' })).toBe('Edwards nXDS')
  })
})

const BASE: RuleParams = {
  source: 'metric', metric: '', board: '', channel: null, rate: 'event_rate', measure: 'percent', path: '',
  condition: 'above', threshold: 1, low: 0, high: 1, no_data_seconds: 300, percent: 20, within_seconds: 60,
  equals: 0, seconds: 60, hysteresis: 0, clear_seconds: 0, applies: 'always', run_types: [], message: '',
  unit: '', poll_seconds: 10,
}
const spec = (key: SourceSpec['key'], needs: string[] = []): SourceSpec =>
  ({ key, label: key, description: '', needs, unit: 'µA', history: false, conditions: ['above', 'below'] }) as SourceSpec
const rule = (params: Partial<RuleParams>): BuilderRule =>
  ({ type: 'measurement', name: 'r', enabled: true, severity: 'warning', repeat_seconds: 0, on_critical: 'none',
     transports: [], params: { ...BASE, ...params } }) as BuilderRule

describe('alert rules on gauges, pumps and current monitors', () => {
  it('asks for the reading or the monitor', () => {
    expect(ruleProblems(rule({ source: 'slow_control' }), spec('slow_control', ['metric']))).toEqual(['Choose the reading.'])
    expect(ruleProblems(rule({ source: 'current_monitor', monitor: '' }), spec('current_monitor', ['monitor'])))
      .toEqual(['Choose the monitor.'])
    expect(ruleProblems(rule({ source: 'current_monitor', monitor: 'm2' }), spec('current_monitor', ['monitor']))).toEqual([])
  })

  it('reads back with the names the pickers know', () => {
    sourceNames.set('slow_control:slowcontrol.gauges.target', 'Gauges: Target')
    sourceNames.set('current_monitor:m2', 'Collimator left')
    expect(sourceWords({ ...BASE, source: 'slow_control', metric: 'slowcontrol.gauges.target' })).toBe('Gauges: Target')
    expect(sourceWords({ ...BASE, source: 'current_monitor', monitor: 'm2', channel: null })).toBe('Collimator left')
    expect(sourceWords({ ...BASE, source: 'current_monitor', monitor: 'm2', channel: 1 })).toBe('Collimator left channel 1')
  })

  it('keeps the monitor only for its own source', () => {
    const from = { ...BASE, source: 'current_monitor' as const, monitor: 'm2' }
    expect(changeSource(from, spec('beam_current')).monitor).toBe('')
    expect(changeSource(from, spec('current_monitor', ['monitor'])).monitor).toBe('m2')
  })
})
