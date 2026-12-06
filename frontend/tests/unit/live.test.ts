import { describe, expect, it } from 'vitest'
import { LiveCache, LiveError, liveKey, type LiveAnswer, type LiveItem } from '../../src/lib/live'

/** A server: answers each path with its value in `data`, fingerprinted by content. */
function fakeServer(data: Record<string, unknown>) {
  const calls: LiveItem[][] = []
  const transport = async (items: LiveItem[]): Promise<LiveAnswer[]> => {
    calls.push(items)
    return items.map((it) => {
      if (!(it.path in data)) return { status: 404, data: { error: 'no' } }
      const v = JSON.stringify(data[it.path])
      return it.have === v ? { v, same: true as const } : { v, status: 200, data: data[it.path] }
    })
  }
  return { calls, transport }
}

describe('the live cache', () => {
  it('sends the requests of one moment together, once per key', async () => {
    const srv = fakeServer({ '/a': { x: 1 }, '/b': [1, 2] })
    const live = new LiveCache(srv.transport, () => false)
    const [a1, a2, b] = await Promise.all([live.get('/a'), live.get('/a'), live.get('/b')])
    expect(srv.calls).toHaveLength(1)
    expect(srv.calls[0].map((i) => i.path)).toEqual(['/a', '/b'])
    expect(a1.data).toEqual({ x: 1 })
    expect(b.data).toEqual([1, 2])
    expect(a1.changed && a2.changed).toBe(true)
    // Each caller has its own copy.
    ;(a1.data as any).x = 99
    expect((a2.data as any).x).toBe(1)
  })

  it('asks with what it has, and keeps it when unchanged', async () => {
    const data: Record<string, unknown> = { '/h': { bins: [1, 2, 3] } }
    const srv = fakeServer(data)
    const live = new LiveCache(srv.transport, () => false)
    await live.get('/h')
    const again = await live.get('/h')
    expect(srv.calls[1][0].have).toBe(JSON.stringify({ bins: [1, 2, 3] }))
    expect(again).toEqual({ data: { bins: [1, 2, 3] }, changed: false })
    data['/h'] = { bins: [1, 2, 4] }
    expect(await live.get('/h')).toEqual({ data: { bins: [1, 2, 4] }, changed: true })
    expect(live.peek('/h')).toEqual({ bins: [1, 2, 4] })
  })

  it('keys by the parameters, in any order', async () => {
    expect(liveKey('/h', { b: 2, a: 1, c: undefined })).toBe('/h?a=1&b=2')
    const srv = fakeServer({ '/h': 1 })
    const live = new LiveCache(srv.transport, () => false)
    await Promise.all([live.get('/h', { width: 600 }), live.get('/h', { width: 300 })])
    expect(srv.calls[0]).toHaveLength(2)
    expect(srv.calls[0][0].params).toEqual({ width: '600' })
  })

  it('answers from the cache within maxAge, without asking', async () => {
    let t = 1000
    const srv = fakeServer({ '/s': { r: 5 } })
    const live = new LiveCache(srv.transport, () => false, () => t)
    await live.get('/s', {}, { maxAgeMs: 1000 })
    t += 500
    expect((await live.get('/s', {}, { maxAgeMs: 1000 })).data).toEqual({ r: 5 })
    expect(srv.calls).toHaveLength(1)
    t += 600
    await live.get('/s', {}, { maxAgeMs: 1000 })
    expect(srv.calls).toHaveLength(2)
  })

  it('refuses as the API client does, and passes a failed request to every waiter', async () => {
    const srv = fakeServer({})
    const live = new LiveCache(srv.transport, () => false)
    const err = await live.get('/missing').catch((e) => e)
    expect(err).toBeInstanceOf(LiveError)
    expect(err.response.status).toBe(404)
    const down = new LiveCache(async () => { throw new Error('network') }, () => false)
    const results = await Promise.allSettled([down.get('/a'), down.get('/b')])
    expect(results.map((r) => r.status)).toEqual(['rejected', 'rejected'])
  })

  it('holds pausable requests while the tab is hidden', async () => {
    let hidden = true
    const srv = fakeServer({ '/spectrum': 1, '/stats': 2 })
    const live = new LiveCache(srv.transport, () => hidden)
    const spectrum = live.get('/spectrum', {}, { pausable: true })
    const stats = await live.get('/stats')
    expect(stats.data).toBe(2)
    expect(srv.calls.map((c) => c.map((i) => i.path))).toEqual([['/stats']])
    hidden = false
    await live.flush()
    expect((await spectrum).data).toBe(1)
  })
})
