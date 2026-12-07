/** The allowed range of a number field, as shown beside it: "0–16383", "≥ 1", "≤ 100". */
export function rangeText(min?: number | string, max?: number | string): string {
  const lo = min === undefined || min === '' ? undefined : Number(min)
  const hi = max === undefined || max === '' ? undefined : Number(max)
  const fmt = (n: number) => (Number.isInteger(n) ? String(n) : String(Number(n.toPrecision(6))))
  if (lo !== undefined && hi !== undefined) return `${fmt(lo)}–${fmt(hi)}`
  if (lo !== undefined) return `≥ ${fmt(lo)}`
  if (hi !== undefined) return `≤ ${fmt(hi)}`
  return ''
}
