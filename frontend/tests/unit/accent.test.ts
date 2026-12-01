import { describe, expect, it } from 'vitest'

import { accentCss, hexToHsl, isAccent } from '@/lib/accent'

describe("the installation's accent colour", () => {
  it('is #rrggbb and nothing else', () => {
    expect(isAccent('#1d4ed8')).toBe(true)
    for (const no of ['', '1d4ed8', '#1d4', '#1d4ed8;}', 'red', null, 7]) expect(isAccent(no)).toBe(false)
  })

  it('converts to hue, saturation and lightness', () => {
    expect(hexToHsl('#ff0000')).toEqual([0, 100, 50])
    expect(hexToHsl('#00ff00')).toEqual([120, 100, 50])
    expect(hexToHsl('#0000ff')).toEqual([240, 100, 50])
    expect(hexToHsl('#808080')).toEqual([0, 0, 50.2])
  })

  it('gives each theme a shade that can be read', () => {
    // A pale yellow: darkened for the light theme, kept light for the dark one.
    const css = accentCss('#ffee88')
    expect(css).toContain(':root{--primary:51.4 100% 45%')
    expect(css).toContain('.dark{--primary:51.4 85% 76.7%')
    // A dark blue: kept for the light theme, lifted for the dark one.
    expect(accentCss('#1e3a8a')).toContain('.dark{--primary:224.4 64.3% 62%')
  })

  it('writes no rule for anything that is not a colour', () => {
    expect(accentCss('')).toBe('')
    expect(accentCss('#fff;} body{display:none')).toBe('')
    expect(accentCss(undefined)).toBe('')
  })
})
