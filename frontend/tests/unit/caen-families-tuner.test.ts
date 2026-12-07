import { describe, expect, it } from 'vitest'
import { caenFamilyOf, isLegacyPha } from '@/lib/caen-family'
import {
  filterGain, filterSamples, filterTimeNs, nsPerUnitFor, riseUnitsMax, trapezoidLimitNs, type Shaping,
} from '@/lib/trapezoid-scale'
import {
  boardTiming, controlsFor, formatControl, preSamplesPerUnit, rawMax, recordAddress, recordSamplesPerUnit,
  riseFlatLimitNs, specTiming,
} from '@/components/tuner/units'
import { findRegKey } from '@/components/tuner/controls-panel'

const shaping = (rise: number, decay: number, extra: Partial<Shaping> = {}): Shaping =>
  ({ riseUnits: rise, decayUnits: decay, samplesPerUnit: 4, ...extra })

describe('decimation (UM5678 p.17-18)', () => {
  it('k and M stay in register units × 4; the time in ns grows by 2^dec', () => {
    expect(filterSamples(shaping(200, 5000, { decimation: 2 }))).toEqual({ k: 800, m: 20000 })
    expect(filterGain(shaping(200, 5000, { decimation: 2 }))).toBeCloseTo(filterGain(shaping(200, 5000)))
    expect(filterGain(shaping(200, 5000, { decimation: 2, decimationGain: 2 })))
      .toBeCloseTo(4 * filterGain(shaping(200, 5000)))
    expect(filterTimeNs(100, 16, 2)).toBe(6400)
  })
  it('the Tuner shows the energy-filter times decimated, not the trigger ones', () => {
    const t = boardTiming('V1725S')
    const specs = controlsFor('DPP-PHA', { family: t.family })
    const rise = specs.find((s) => s.id === 'rise')!
    const tin = specs.find((s) => s.id === 'tin')!
    expect(formatControl(rise, 100, t, 1)).toBe('3200 ns')
    expect(formatControl(tin, 10, t, 1)).toBe('160 ns')
  })
})

describe('families and firmware generations', () => {
  it('names the family and the legacy x724 firmware', () => {
    expect(caenFamilyOf('V1725S')).toBe('x725')
    expect(caenFamilyOf('DT5790')).toBe('x720')
    expect(isLegacyPha('V1724', '128.53')).toBe(true)
    expect(isLegacyPha('V1724', '128.78')).toBe(false)
    expect(isLegacyPha('V1724', '')).toBe(false)
    expect(isLegacyPha('V1725', '139.20')).toBe(false)
  })
  it('time units per family', () => {
    expect(nsPerUnitFor('DT5781')).toBe(10)
    expect(nsPerUnitFor('V1782')).toBe(10)
    expect(nsPerUnitFor('DT5720')).toBe(8)
    expect(boardTiming('DT5720').phaStepNs).toBe(8)
  })
  it('rise + flat top limits and widths', () => {
    expect(trapezoidLimitNs('V1725')).toBe(16000)
    expect(trapezoidLimitNs('V1730')).toBe(8000)
    expect(trapezoidLimitNs('V1724')).toBe(40000)
    expect(trapezoidLimitNs('V1724', true)).toBe(15000)
    expect(riseFlatLimitNs(boardTiming('V1724', '128.53'))).toBe(15000)
    expect(riseUnitsMax(true)).toBe(1023)
  })
})

describe('x724 controls (UM6769, UM5407)', () => {
  const current = boardTiming('V1724', '128.78')
  const legacy = boardTiming('V1724', '128.53')
  const ids = (t: ReturnType<typeof boardTiming>) => controlsFor('DPP-PHA', { family: t.family, legacy: t.legacy })
  it('peak hold-off counts 80 ns; the current firmware has wider fields', () => {
    const pho = ids(current).find((s) => s.id === 'pho')!
    expect(formatControl(pho, 2, current)).toBe('160 ns')
    expect(rawMax(ids(current).find((s) => s.id === 'tin')!)).toBe(4095)
    expect(rawMax(ids(current).find((s) => s.id === 'tho')!)).toBe(65535)
  })
  it('legacy: narrower fields, trigger hold-off in 80 ns, bit 27 kept', () => {
    const l = ids(legacy)
    expect(rawMax(l.find((s) => s.id === 'rise')!)).toBe(1023)
    expect(rawMax(l.find((s) => s.id === 'tho')!)).toBe(63)
    expect(specTiming(l.find((s) => s.id === 'tho')!, legacy).phaStepNs).toBe(80)
    expect(l.some((s) => s.id === 'pu')).toBe(true)
  })
  it('bit 27 is reserved on the x725/x730 rev5 and the current x724; smoothing counts plain samples', () => {
    expect(controlsFor('DPP-PHA', { family: 'x725' }).some((s) => s.id === 'pu')).toBe(false)
    expect(ids(current).some((s) => s.id === 'pu')).toBe(false)
    expect(ids(current).find((s) => s.id === 'smooth')!.options![0]).toEqual({ value: 1, label: '1 sample' })
  })
  it('record length is board-wide, in 2 samples; pre-trigger in samples (legacy: 2)', () => {
    expect(recordAddress(current)).toBe(0x8020)
    expect(recordSamplesPerUnit(current)).toBe(2)
    expect(preSamplesPerUnit(current)).toBe(1)
    expect(preSamplesPerUnit(legacy)).toBe(2)
    expect(preSamplesPerUnit(boardTiming('V1730'))).toBe(4)
  })
})

describe('PSD controls', () => {
  it('x720 (UM4855): narrower fields, board hold-off, its own options, no CFD', () => {
    const specs = controlsFor('DPP-PSD', { family: 'x720' })
    const by = (id: string) => specs.find((s) => s.id === id)
    expect(rawMax(by('thr')!)).toBe(4095)
    expect(rawMax(by('sgate')!)).toBe(1023)
    expect(rawMax(by('lgate')!)).toBe(16383)
    expect(by('tho')!.address).toBe(0x8074)
    expect(by('csens')!.bits).toEqual([0, 1])
    expect(by('csens')!.options![0].label).toBe('40 fC/LSB')
    expect(by('disc')).toBeUndefined()
    expect(by('cfddelay')).toBeUndefined()
    expect(by('smooth')).toBeUndefined()
  })
  it('x725/x730: 16-bit hold-off, charge sensitivity by input range, CFD interpolation', () => {
    const at2 = controlsFor('DPP-PSD', { family: 'x730' })
    const at05 = controlsFor('DPP-PSD', { family: 'x730', inputRange05: true })
    expect(rawMax(at2.find((s) => s.id === 'tho')!)).toBe(65535)
    expect(at05.find((s) => s.id === 'csens')!.options![0].label).toBe('1.25 fC/LSB')
    expect(at2.find((s) => s.id === 'cfdinterp')!.bits).toEqual([10, 11])
  })
  it('a board register is found for any channel', () => {
    const settings = { reg_8074: { name: 'Trigger Hold-Off Width', value_dec: 5, value_hex: '0x5', channel: 0, address: '0x8074' } }
    expect(findRegKey(settings, 3, 0x8074)).toBe('reg_8074')
  })
})
