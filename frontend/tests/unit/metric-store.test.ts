import { describe, expect, it } from 'vitest'

import {
  connectionLight, daysText, DEFAULT_RETENTION, estimateStoreBytes, formatBytes, isUnreachable,
  metricFailure, retentionProblem, seriesRoute, sourceName,
} from '@/lib/metric-store'

const failed = (status: number, data: object = {}) => ({ response: { status, data } })

describe('the light on the Stats page', () => {
  it('says it is checking until the first answer', () => {
    expect(connectionLight(null, 'localhost', 80).state).toBe('checking')
  })

  it('names the built-in store, not a server, for an experiment without Graphite', () => {
    const light = connectionLight({ reachable: true, error: '', backend: 'builtin', label: 'Built-in store' }, 'localhost', 80)
    expect(light).toMatchObject({ state: 'ok', text: 'Built-in store' })
    expect(light.title).not.toMatch(/Graphite/)
    expect(sourceName({ reachable: true, error: '', backend: 'builtin' }, 'localhost', 80)).toBe('Built-in store')
  })

  it('names the Graphite host, up or down', () => {
    expect(connectionLight({ reachable: true, error: '', backend: 'graphite' }, 'lunaserver', 80))
      .toMatchObject({ state: 'ok', text: 'lunaserver connected' })
    const down = connectionLight({ reachable: false, error: 'No answer from the Graphite server.', backend: 'graphite' }, 'lunaserver', 80)
    expect(down).toMatchObject({ state: 'down', text: 'lunaserver not answering', title: 'No answer from the Graphite server.' })
    expect(sourceName({ reachable: false, error: '', backend: 'graphite', label: 'lunaserver:80' }, 'x', 1)).toBe('lunaserver:80')
  })

  it('reads the answer of a server from before the built-in store as Graphite', () => {
    expect(connectionLight({ reachable: true, error: '' }, 'lunaserver', '8080').title)
      .toBe('Graphite at lunaserver:8080 is answering')
    expect(sourceName(null, 'lunaserver', '8080')).toBe('lunaserver:8080')
  })

  it('says a store that cannot be read, in its own words', () => {
    const down = connectionLight({ reachable: false, error: 'The built-in store (metrics.db in the experiment directory) cannot be read.', backend: 'builtin' }, 'localhost', 80)
    expect(down.state).toBe('down')
    expect(down.title).toMatch(/metrics\.db/)
  })
})

describe('a metric request that failed', () => {
  it('is "not answering" for a metric server that is down, with the server\'s sentence', () => {
    const error = failed(503, { reason: 'unreachable', backend: 'graphite', message: 'Graphite at lunaserver:80 is not answering.' })
    expect(metricFailure(error)).toBe('Graphite at lunaserver:80 is not answering.')
    expect(isUnreachable(error)).toBe(true)
    expect(metricFailure(failed(503))).toBe('The metric server is not answering.')
    expect(metricFailure(failed(503, { backend: 'builtin' }))).toBe('The built-in store cannot be read.')
  })

  it('passes on what the server said about a request it could not use', () => {
    expect(metricFailure(failed(400, { reason: 'bad_request', message: "Invalid offset unit 'm'" }))).toBe("Invalid offset unit 'm'")
    expect(isUnreachable(failed(400, { reason: 'bad_request' }))).toBe(false)
  })

  it('says when something else answers at the Graphite address', () => {
    expect(metricFailure(failed(502, { reason: 'bad_answer' }))).toMatch(/not Graphite/)
  })

  it('leaves other failures to the caller', () => {
    expect(metricFailure(failed(401))).toBeNull()
    expect(metricFailure(failed(404, { error: 'Path not found' }))).toBeNull()
    expect(metricFailure(new Error('Network Error'))).toBeNull()
    expect(metricFailure(undefined)).toBeNull()
    expect(isUnreachable(new Error('Network Error'))).toBe(false)
  })
})

describe('how long the built-in store keeps what', () => {
  it('accepts the default', () => {
    expect(retentionProblem(DEFAULT_RETENTION)).toBeNull()
  })

  it('wants whole days within the limits', () => {
    expect(retentionProblem({ ...DEFAULT_RETENTION, raw_days: 0 })).toBe('Full resolution: from 1 to 366 days.')
    expect(retentionProblem({ ...DEFAULT_RETENTION, raw_days: 2.5 })).toBe('Full resolution: a whole number of days.')
    expect(retentionProblem({ ...DEFAULT_RETENTION, minute_days: NaN })).toBe('One-minute averages: a whole number of days.')
    expect(retentionProblem({ ...DEFAULT_RETENTION, ten_minute_days: 99999 })).toMatch(/^Ten-minute averages: from 3 to/)
  })

  it('wants each coarser level kept longer', () => {
    expect(retentionProblem({ raw_days: 30, minute_days: 7, ten_minute_days: 3650 })).toMatch(/longer than the finer/)
    expect(retentionProblem({ raw_days: 3, minute_days: 90, ten_minute_days: 90 })).toMatch(/longer than the finer/)
  })

  it('says periods the way one would', () => {
    expect([daysText(1), daysText(3), daysText(90), daysText(365), daysText(1825)])
      .toEqual(['1 day', '3 days', '90 days', '365 days', '5 years'])
  })

  it('estimates the size from what is kept', () => {
    // 100 metrics a second: 3 days of seconds dominate.
    const bytes = estimateStoreBytes(DEFAULT_RETENTION, 100)
    expect(bytes).toBe(100 * (3 * 86400 + 90 * 1440 + 1825 * 144) * 27)
    expect(formatBytes(bytes)).toBe('1.64 GB')
    expect(estimateStoreBytes({ raw_days: 1, minute_days: 30, ten_minute_days: 365 }, 100))
      .toBeLessThan(estimateStoreBytes(DEFAULT_RETENTION, 100))
    expect([formatBytes(0), formatBytes(2048), formatBytes(5 * 1024 * 1024), formatBytes(-1)])
      .toEqual(['0 B', '2.0 kB', '5.0 MB', '—'])
  })
})

describe('where a dashboard card reads its series', () => {
  it('uses the generic route for a metric path, whatever the laboratory', () => {
    expect(seriesRoute('lab.vacuum.pressure')).toBe('/stats/metric/lab.vacuum.pressure')
    expect(seriesRoute('accelerator.terminal_voltage')).toBe('/stats/metric/accelerator.terminal_voltage')
    expect(seriesRoute(' pressure ')).toBe('/stats/metric/pressure')
    expect(seriesRoute('metric/lab.vacuum.pressure')).toBe('/stats/metric/lab.vacuum.pressure')
  })

  it('keeps the old fixed names working for cards that were set up with them', () => {
    expect(seriesRoute('terminal_voltage')).toBe('/stats/terminal_voltage')
    expect(seriesRoute('column_current')).toBe('/stats/column_current')
    expect(seriesRoute('extraction_voltage')).toBe('/stats/extraction_voltage')
    expect(seriesRoute('/board_rates/')).toBe('/stats/board_rates')
  })
})
