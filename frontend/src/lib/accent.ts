/**
 * The installation's accent colour (Settings → Installation) as the pages'
 * --primary: a laboratory gives one '#rrggbb', and both themes get a shade of
 * it that can be read — dark enough behind white text on a light page, light
 * enough on a dark one.
 */

export function isAccent(value: unknown): value is string {
  return typeof value === 'string' && /^#[0-9a-fA-F]{6}$/.test(value)
}

/** [hue 0–360, saturation %, lightness %] of '#rrggbb'. */
export function hexToHsl(hex: string): [number, number, number] {
  const r = parseInt(hex.slice(1, 3), 16) / 255
  const g = parseInt(hex.slice(3, 5), 16) / 255
  const b = parseInt(hex.slice(5, 7), 16) / 255
  const max = Math.max(r, g, b)
  const min = Math.min(r, g, b)
  const l = (max + min) / 2
  let h = 0
  let s = 0
  if (max !== min) {
    const d = max - min
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
    if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) * 60
    else if (max === g) h = ((b - r) / d + 2) * 60
    else h = ((r - g) / d + 4) * 60
  }
  const round = (x: number) => Math.round(x * 10) / 10
  return [round(h), round(s * 100), round(l * 100)]
}

/**
 * The style rules for an accent, or '' for none (the built-in colour).
 * Light theme: no lighter than 45 %, so white text on a button stays legible.
 * Dark theme: no darker than 62 %, with dark text on it.
 */
export function accentCss(hex: unknown): string {
  if (!isAccent(hex)) return ''
  const [h, s, l] = hexToHsl(hex)
  const light = `${h} ${s}% ${Math.min(l, 45)}%`
  const dark = `${h} ${Math.min(s, 85)}% ${Math.max(l, 62)}%`
  return `:root{--primary:${light};--ring:${light};--primary-foreground:0 0% 100%}`
    + `.dark{--primary:${dark};--ring:${dark};--primary-foreground:${h} 40% 8%}`
}
