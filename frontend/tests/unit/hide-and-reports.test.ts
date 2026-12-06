import { describe, expect, it } from 'vitest'
import { alarmHideKey } from '../../src/lib/alarm-rules'
import { channelHideKey } from '../../src/lib/channel-health'
import { runList } from '../../src/components/analysis/reports'

describe('what a person hides', () => {
  it('names an alarm by its rule and board, in the characters the server takes', () => {
    expect(alarmHideKey({ rule_id: 'r1', subject: '' })).toBe('alarm:r1')
    expect(alarmHideKey({ rule_id: 'beam low', subject: 'V1730 0' })).toBe('alarm:beam_low:V1730_0')
  })
  it('names a channel warning by board, channel and kind', () => {
    expect(channelHideKey('0', 3, 'pileup')).toBe('channel:0:3:pileup')
    expect(channelHideKey('sis/1', 0, 'lost')).toBe('channel:sis_1:0:lost')
  })
  it('matches the server: fault|alarm|channel, then letters, digits and _.:-', () => {
    for (const key of [alarmHideKey({ rule_id: 'a b/c', subject: 'x?y' }), channelHideKey('a b', 1, 'dead')]) {
      expect(key).toMatch(/^(fault|alarm|channel):[A-Za-z0-9_.:-]{1,120}$/)
    }
  })
})

describe('the runs of a report', () => {
  it('in ranges', () => {
    expect(runList([12])).toBe('12')
    expect(runList([15, 12, 13, 14])).toBe('12–15')
    expect(runList([20, 12, 14, 15, 16, 14])).toBe('12, 14–16, 20')
    expect(runList([])).toBe('')
  })
})
