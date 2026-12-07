import { describe, expect, it } from 'vitest'
import { finiteNumber, requestError, sessionGone, wholeNumber } from '@/lib/request-error'
import { formatCurrentReadings } from '@/lib/current-monitors'

describe('when a refusal means the session is gone', () => {
  it('401, or the JWT library\'s own 422', () => {
    expect(sessionGone(401, {})).toBe(true)
    expect(sessionGone(422, { msg: 'Signature verification failed' })).toBe(true)
  })
  it('not a route\'s own 422, such as a calibration fit on too few counts', () => {
    expect(sessionGone(422, { error: 'Too few counts' })).toBe(false)
    expect(sessionGone(422, { message: 'Zoom on a peak first' })).toBe(false)
    expect(sessionGone(403, { msg: 'x' })).toBe(false)
    expect(sessionGone(undefined, null)).toBe(false)
  })
})

describe('what a failed request says', () => {
  it('"not reachable" only without an answer', () => {
    expect(requestError(new Error('Network Error'))).toBe('DAQ server not reachable.')
    expect(requestError({ response: { status: 500, data: { message: 'Disk full' } } })).toBe('Disk full')
    expect(requestError({ response: { status: 409, data: { error: 'Busy' } } })).toBe('Busy')
    expect(requestError({ response: { status: 403, data: {} } }, 'Not saved.')).toBe('Not saved. (HTTP 403)')
  })
  it('form numbers are never NaN', () => {
    expect(wholeNumber('')).toBeNull()
    expect(wholeNumber('1.5')).toBeNull()
    expect(wholeNumber(' 10001 ')).toBe(10001)
    expect(finiteNumber('abc')).toBeNull()
    expect(finiteNumber('2.5')).toBe(2.5)
  })
})

describe('current readings in a unit that shows them', () => {
  it('0.0004 µA reads as nA, not 0.000 µA', () => {
    expect(formatCurrentReadings(0.0004)).toBe('0.400 nA')
  })
  it('channels in order, in one unit', () => {
    expect(formatCurrentReadings({ 1: 2, 0: 10.5 })).toBe('Ch0 10.500 · Ch1 2.000 µA')
  })
})
