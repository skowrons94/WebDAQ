import { describe, expect, it } from 'vitest'
import { decompositionFor } from '@/lib/caen-bitfields'
import { registerSpec, isRegisterHidden, isCoupleWide, sameRegister } from '@/lib/caen-register-specs'
import { getFieldOptions, getRegisterOptions, getRegisterDoc } from '@/lib/caen-registers'
import { registerContext, isLegacyPha, caenFamilyOf } from '@/lib/caen-family'

const pha725 = registerContext('V1725S', 'DPP-PHA')
const pha730 = registerContext('DT5730', 'DPP-PHA')
const psd725 = registerContext('V1725', 'DPP-PSD')
const pha724 = registerContext('V1724', 'DPP-PHA', '128.78')
const pha724legacy = registerContext('V1724', 'DPP-PHA', '128.53')
const pha782 = registerContext('V1782', 'DPP-PHA', '128.80')
const psd720 = registerContext('DT5720B', 'DPP-PSD')

const names = (fields: { name: string }[] | null) => (fields ?? []).map((f) => f.name)
const labels = (opts: { label: string }[] | null) => (opts ?? []).map((o) => o.label)

describe('CAEN registers per family and firmware', () => {
  it('gives the 12C+12C V1724G (AMC 128.81) the current x724 probe codes', () => {
    const v1724g = registerContext('V1724G', 'DPP-PHA', '128.81 - Build 9801')
    expect(v1724g).toEqual({ family: 'x724', dpp: 'DPP-PHA', legacy: false })
    const dp = getFieldOptions('Digital Virtual Probe 1', 'DPP-PHA', v1724g) ?? []
    // UM6769 p.44: 1010 is the zero-crossing window (not "RC-CR crossing"), 1101 Peak Ready.
    expect(dp.find((o) => o.value === 0xa)?.label).toBe('Zero Crossing Window')
    expect(dp.find((o) => o.value === 0xd)?.label).toBe('Peak Ready')
  })

  it('tells the families and the legacy x724 firmware apart', () => {
    expect([caenFamilyOf('VX1730SB'), caenFamilyOf('N6724'), caenFamilyOf('DT5790')]).toEqual(['x730', 'x724', 'x720'])
    expect(isLegacyPha('V1724', '128.53')).toBe(true)
    expect(isLegacyPha('V1724', '128.64')).toBe(false)
    expect(isLegacyPha('V1724', '')).toBe(false)              // unknown: the current firmware
    expect(isLegacyPha('V1725', '128.10')).toBe(false)
  })

  it('x725/x730 DPP-PHA: no pile-up bit (reserved in rev5), coincidence tagging and the motherboard signal', () => {
    const ctrl1 = names(decompositionFor('DPP Algorithm Control', pha725))
    expect(ctrl1).not.toContain('Enable Pile-Up')
    const ctrl2 = names(decompositionFor('DPP Algorithm Control 2', pha725))
    expect(ctrl2).toEqual(expect.arrayContaining(['Tag Correlated Events', 'Signal to Motherboard']))
    expect(labels(getFieldOptions('Signal to Motherboard', 'DPP-PHA', pha725))).toContain('Self-trigger (default)')
    expect(names(decompositionFor('Veto Width', pha725))).toEqual(['Veto Width', 'Veto Width Step'])
    expect(labels(getFieldOptions('Veto Width Step', 'DPP-PHA', pha730))[0]).toBe('8 ns')
    expect(names(decompositionFor('Advanced Coincidence', pha725))).toContain('Advanced Coincidence')
  })

  it('x725/x730 time units, decimation and ranges', () => {
    expect(registerSpec('Peak Hold-Off', pha725).nsPerUnit).toBe(16)
    expect(registerSpec('Shaped Trigger Width', pha730).nsPerUnit).toBe(8)
    expect(registerSpec('Rise Time Validation Window', pha725).nsPerUnit).toBe(4)     // samples
    expect(registerSpec('Trapezoid Rise Time', pha725, 2).nsPerUnit).toBe(64)          // ×4 decimation
    expect(registerSpec('Peaking Time', pha725, 2).nsPerUnit).toBe(16)
    expect(registerSpec('Input Rise Time', pha725).max).toBe(255)
    expect(registerSpec('Record Length', pha725).note).toBe('× 8 samples')
    expect(isCoupleWide('Record Length', pha725)).toBe(true)
  })

  it('x725/x730 DPP-PSD: inverted digital-trace bit, charge sensitivity by range, CFD fields, PSD cut', () => {
    const board = decompositionFor('Board Configuration', psd725)!
    expect(board.find((f) => f.name === 'Enable Digital Probe')?.invert).toBe(true)
    expect(labels(getFieldOptions('Charge Sensitivity', 'DPP-PSD', psd725))[0]).toBe('5 fC')
    expect(labels(getFieldOptions('Charge Sensitivity', 'DPP-PSD', psd725, { halfVpp: true }))[0]).toBe('1.25 fC')
    expect(names(decompositionFor('CFD Settings', psd725))).toEqual(['CFD Delay', 'CFD Fraction', 'Interpolation Points'])
    const ctrl1 = names(decompositionFor('DPP Algorithm Control', psd725))
    expect(ctrl1).toEqual(expect.arrayContaining(['Charge Zero Suppression', 'Opposite-Polarity Check']))
    expect(ctrl1).not.toContain('Inhibit Zero Crossing')
    expect(registerSpec('Threshold for the PSD', psd725)).toMatchObject({ max: 1023, unit: '' })
    expect(registerSpec('Long Gate', psd725)).toMatchObject({ nsPerUnit: 4, max: 65535 })
    expect(registerSpec('Trigger Hold-Off Width', psd725).max).toBe(65535)
    expect(getRegisterDoc('Trigger Threshold', psd725)?.description).not.toMatch(/RC-CR2/)
  })

  it('x724/x781/x782 current firmware: its own fields and codes', () => {
    expect(labels(getFieldOptions('Trigger Mode', 'DPP-PHA', pha724))).toEqual(
      ['Normal (self-trigger)', 'Neighbour', 'Coincidence', 'Anti-coincidence'])
    expect(labels(getRegisterOptions('RC-CR2 Smoothing Factor', pha724))).toEqual(
      ['1 sample', '2 samples', '4 samples', '8 samples', '16 samples', '32 samples'])
    const ctrl1 = names(decompositionFor('DPP Algorithm Control', pha724))
    expect(ctrl1).not.toContain('Decimation')
    expect(ctrl1).toEqual(expect.arrayContaining(['Spike Rejection', 'TAC Mode', 'Energy Skim']))
    expect(ctrl1).not.toContain('Fast Triangular Filter')
    expect(names(decompositionFor('DPP Algorithm Control', pha782))).toContain('Fast Triangular Filter')
    expect(names(decompositionFor('DPP Algorithm Control 2', pha724))).toEqual(
      ['Veto Source Mask', 'TRG-OUT Channel Signal', 'TRG-IN Count Only', 'Count Trigger Step'])
    const board = names(decompositionFor('Board Configuration', pha724))
    expect(board).toContain('Energy Mode')
    expect(board).not.toContain('Enable Extras')
    expect(board).not.toContain('Decimated Samples')
    expect(labels(getFieldOptions('Digital Virtual Probe 1', 'DPP-PHA', pha724))).toContain('Peak Ready')
    expect(labels(getFieldOptions('Baseline Averaging Window', 'DPP-PHA', pha724))[7]).toBe('32768 samples')
    expect(registerSpec('Peak Hold-Off', pha724).nsPerUnit).toBe(80)
    expect(registerSpec('Trigger Hold-Off Width', pha724)).toMatchObject({ nsPerUnit: 10, max: 65535 })
    expect(registerSpec('Record Length', pha724).note).toBe('× 2 samples')
    expect(isRegisterHidden('Input Dynamic Range', pha724)).toBe(true)
    expect(labels(getRegisterOptions('Input Dynamic Range/Coarse Gain', registerContext('V1781', 'DPP-PHA'))))
      .toEqual(['0.3 Vpp', '1 Vpp', '3 Vpp', '10 Vpp'])
    // The name the server writes now, and the curated "Input range" row finds it
    // (also under the older combined name of earlier dumps).
    expect(labels(getRegisterOptions('Coarse Gain', registerContext('V1781', 'DPP-PHA'))))
      .toEqual(['0.3 Vpp', '1 Vpp', '3 Vpp', '10 Vpp'])
    expect(sameRegister('Coarse Gain', 'Coarse Gain')).toBe(true)
    expect(sameRegister('Input Dynamic Range/Coarse Gain', 'Coarse Gain')).toBe(true)
    expect(sameRegister('Input Dynamic Range/Coarse Gain', 'Input Dynamic Range')).toBe(false)
    expect(getRegisterDoc('Coarse Gain')?.description).toMatch(/x781/)
  })

  it('x724 legacy firmware: no DPP Algorithm Control 2, decimation and pile-up energy present', () => {
    expect(decompositionFor('DPP Algorithm Control 2', pha724legacy)).toBeNull()
    expect(isRegisterHidden('DPP Algorithm Control 2', pha724legacy)).toBe(true)
    expect(names(decompositionFor('DPP Algorithm Control', pha724legacy))).toEqual(
      expect.arrayContaining(['Decimation', 'Enable Pile-Up']))
    expect(names(decompositionFor('Board Configuration', pha724legacy))).not.toContain('Automatic Data Flush')
    expect(labels(getFieldOptions('Digital Virtual Probe 1', 'DPP-PHA', pha724legacy))[0]).toBe('RT Discrimination Width')
    expect(registerSpec('Trigger Hold-Off Width', pha724legacy)).toMatchObject({ nsPerUnit: 80, max: 63 })
  })

  it('x720 DPP-PSD: its own tables, no reserved bits, board-wide timing', () => {
    expect(labels(getFieldOptions('Charge Sensitivity', 'DPP-PSD', psd720))).toEqual(['40 fC', '160 fC', '640 fC', '2.56 pC'])
    expect(labels(getFieldOptions('Baseline Averaging Window', 'DPP-PSD', psd720)).slice(0, 4)).toEqual(
      ['Fixed (from 0x1n64)', '8 samples', '32 samples', '128 samples'])
    const ctrl1 = names(decompositionFor('DPP Algorithm Control', psd720))
    expect(ctrl1).toContain('Extended Time Stamp')
    expect(ctrl1).not.toEqual(expect.arrayContaining(['Over Range Rejection']))
    expect(ctrl1).not.toContain('Trigger Hysteresis')
    expect(names(decompositionFor('Board Configuration', psd720))).toEqual(
      expect.arrayContaining(['Digital Virtual Probe 3', 'Digital Virtual Probe 4']))
    expect(labels(getFieldOptions('Digital Virtual Probe 3', 'DPP-PSD', psd720))[0]).toBe('External trigger')
    expect(registerSpec('Trigger Threshold', psd720).max).toBe(4095)
    expect(registerSpec('Pre Trigger', psd720).note).toBe('samples')
    expect(registerSpec('Trigger Hold-Off Width', psd720)).toMatchObject({ nsPerUnit: 8 })
    expect(registerSpec('Short Gate Width', psd720)).toMatchObject({ nsPerUnit: 4, max: 1023 })
    expect(decompositionFor('DPP Algorithm Control 2', psd720)).toBeNull()
    expect(isRegisterHidden('Input Dynamic Range', psd720)).toBe(true)
    expect(isRegisterHidden('Input Dynamic Range', psd725)).toBe(false)
  })
})
