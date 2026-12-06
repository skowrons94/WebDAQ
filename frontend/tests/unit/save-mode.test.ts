import { describe, expect, it } from 'vitest'
import { hasWritingGate, saveMode, SAVE_MODE_LABELS } from '../../src/lib/save-mode'

const gate = (over: Record<string, unknown> = {}) => ({
  enabled: true, write: true, channels: [{ board: '0', channel: 0 }], ...over,
}) as any
const cfg = (over: Record<string, unknown> = {}) => ({
  version: 1, latency_ms: 2000, offsets_ns: {}, raw_data: true, coincidence_file: true, gates: [gate()], ...over,
}) as any

describe('what a saved run keeps', () => {
  it('reads the four choices from saving and the coincidence settings', () => {
    expect(saveMode(false, cfg())).toBe('none')
    expect(saveMode(true, cfg({ coincidence_file: false }))).toBe('raw')
    expect(saveMode(true, cfg())).toBe('both')
    expect(saveMode(true, cfg({ raw_data: false }))).toBe('coinc')
  })
  it('says binary when no gate writes, whatever was chosen (as the server does)', () => {
    expect(saveMode(true, cfg({ raw_data: false, gates: [gate({ write: false })] }))).toBe('raw')
    expect(saveMode(true, cfg({ gates: [gate({ enabled: false })] }))).toBe('raw')
    expect(saveMode(true, cfg({ gates: [gate({ channels: [] })] }))).toBe('raw')
    expect(saveMode(true, null)).toBe('raw')
  })
  it('offers the coincidence choices only with a gate that writes', () => {
    expect(hasWritingGate(cfg())).toBe(true)
    expect(hasWritingGate(cfg({ gates: [gate({ write: false })] }))).toBe(false)
    expect(hasWritingGate(null)).toBe(false)
  })
  it('has words for each', () => {
    expect(SAVE_MODE_LABELS).toEqual({ none: 'off', raw: 'binary', both: 'binary and coincidences', coinc: 'coincidences' })
  })
})
