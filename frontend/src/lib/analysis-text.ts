/**
 * The short line under a node's name in the Analysis library: its first
 * sentence. The whole description (assumptions, limits, how errors are
 * treated) is in the node's inspector, readable before anything is run.
 */
export function nodeSummary(description: string, limit = 80): string {
  const text = (description || '').trim().replace(/\s+/g, ' ')
  // A full stop followed by a space and not inside a number ("0.9933") ends it.
  const end = text.search(/[.;:](\s|$)/)
  const first = end >= 0 ? text.slice(0, end + (text[end] === '.' ? 1 : 0)) : text
  return first.length > limit ? `${first.slice(0, limit - 1).trimEnd()}…` : first
}
