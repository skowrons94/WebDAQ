import { describe, expect, it } from 'vitest'

import { channelHref, readChannelSelection } from '@/lib/channel-links'

describe('a link that carries the channel', () => {
  it('round-trips board and channel', () => {
    const href = channelHref('histograms', { board: '0', channel: 1 })
    expect(href).toBe('/dashboard?tab=histograms&board=0&channel=1')
    expect(readChannelSelection(href.split('?')[1])).toEqual({ board: '0', channel: 1 })
  })
  it('keeps a whole-board link without a channel, and refuses nonsense', () => {
    expect(readChannelSelection('tab=health&board=3')).toEqual({ board: '3' })
    expect(readChannelSelection('board=../x')).toBeNull()
    expect(readChannelSelection('board=1&channel=-2')).toEqual({ board: '1' })
    expect(readChannelSelection('tab=health')).toBeNull()
  })
})
