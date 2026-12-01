/**
 * Help inside the program: the manual (doc/*.md, copied into the pages by
 * scripts/build-help.mjs) read, searched and linked to from the pages.
 *
 * Pure functions: where a heading's anchor comes from, which part of a chapter
 * a "?" opens, what a search finds, where a link inside the manual leads. The
 * pages that show it are in src/components/help. Tested against the real
 * chapters in tests/unit/help.test.ts, including that every "?" in
 * help-map.json points at a section that exists.
 */
import helpMap from './help-map.json'

export const HELP_FILES = '/help-files'

export type HelpDoc = { id: string; group: string; title: string }
export type HelpManifest = { docs: HelpDoc[] }

export type HelpSection = {
  /** The chapter. */
  doc: string
  /** '' for the chapter's own title. */
  anchor: string
  title: string
  level: number
  /** The text under the heading, up to the next one, without markup. */
  text: string
}

/**
 * The anchor of a heading, as the published manual makes it (MyST's
 * heading anchors, which follow GitHub): lower case, punctuation dropped,
 * spaces to dashes.
 */
export function slugify(title: string): string {
  return title.trim().toLowerCase()
    .replace(/[^a-z0-9_\u00c0-\uffff\- ]/g, '')
    .replace(/ /g, '-')
}

/** A second heading with the same words gets -1, the third -2. */
export function uniqueSlug(title: string, used: Map<string, number>): string {
  const base = slugify(title)
  const seen = used.get(base) ?? 0
  used.set(base, seen + 1)
  return seen ? `${base}-${seen}` : base
}

/** A heading's words without their Markdown: `code`, **bold**, [links](x). */
export function plain(text: string): string {
  return text
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/<[^>]+>/g, '')
    .replace(/[`*]/g, '')
    .replace(/(^|\s)_([^_]+)_(?=\s|$|[.,;:])/g, '$1$2')
    .trim()
}

type Heading = { line: number; level: number; title: string; anchor: string }

/** The headings of a chapter, with the line each stands on; code blocks are skipped. */
export function headings(markdown: string): Heading[] {
  const used = new Map<string, number>()
  const out: Heading[] = []
  let fence: string | null = null
  markdown.split(/\r?\n/).forEach((text, line) => {
    const mark = /^\s*(`{3,}|~{3,}|:{3,})/.exec(text)
    if (mark) {
      if (fence === null) fence = mark[1][0]
      else if (mark[1][0] === fence) fence = null
      return
    }
    if (fence !== null) return
    const found = /^(#{1,6})\s+(.+?)\s*#*\s*$/.exec(text)
    if (!found) return
    const title = plain(found[2])
    out.push({ line, level: found[1].length, title, anchor: uniqueSlug(title, used) })
  })
  return out
}

/** The sections of a chapter, for the search and for checking links. */
export function sections(doc: string, markdown: string): HelpSection[] {
  const lines = markdown.split(/\r?\n/)
  const found = headings(markdown)
  return found.map((heading, index) => {
    const end = index + 1 < found.length ? found[index + 1].line : lines.length
    const text = plain(lines.slice(heading.line + 1, end).join(' ')
      .replace(/^\s*(`{3,}|:{3,})\{?[a-z]*\}?/gm, ' ').replace(/[|#>]/g, ' ').replace(/-{3,}/g, ' '))
      .replace(/\s+/g, ' ')
    return { doc, anchor: index === 0 && heading.level === 1 ? '' : heading.anchor,
             title: heading.title, level: heading.level, text }
  })
}

/**
 * The part of a chapter a "?" opens: the heading with that anchor and all
 * that belongs to it (up to the next heading of the same or a higher level).
 * The whole chapter for '' or an anchor it does not have.
 */
export function sectionMarkdown(markdown: string, anchor: string): string {
  if (!anchor) return markdown
  const lines = markdown.split(/\r?\n/)
  const found = headings(markdown)
  const index = found.findIndex((h) => h.anchor === anchor)
  if (index < 0) return markdown
  const next = found.slice(index + 1).find((h) => h.level <= found[index].level)
  return lines.slice(found[index].line, next ? next.line : lines.length).join('\n')
}

/**
 * The manual is written for Sphinx (MyST): its notes are fenced blocks named
 * {note}, {warning}, …, which plain Markdown would show as code. Here they
 * become quoted paragraphs that start with the word.
 */
export function fromMyst(markdown: string): string {
  const out: string[] = []
  let inside: { fence: string } | null = null
  for (const line of markdown.split(/\r?\n/)) {
    if (inside === null) {
      const open = /^(`{3,}|:{3,})\{(note|warning|tip|important|caution|attention|hint|seealso)\}\s*(.*)$/.exec(line)
      if (open) {
        inside = { fence: open[1] }
        const word = open[2] === 'seealso' ? 'See also' : open[2][0].toUpperCase() + open[2].slice(1)
        out.push(`> **${word}.** ${open[3]}`.trimEnd())
        continue
      }
      // (label)= on its own line is a target for Sphinx, and noise here.
      if (/^\([A-Za-z0-9_-]+\)=\s*$/.test(line)) continue
      out.push(line)
    } else if (line.trim() === inside.fence) {
      inside = null
      out.push('')
    } else {
      out.push(`> ${line}`.trimEnd())
    }
  }
  return out.join('\n')
}

export type HelpLink =
  | { kind: 'help'; doc: string; anchor: string }
  | { kind: 'file'; src: string }
  | { kind: 'external'; href: string }
  | { kind: 'none' }

/** Where a link written in a chapter leads, seen from that chapter. */
export function resolveLink(currentDoc: string, href: string | undefined | null): HelpLink {
  const target = (href ?? '').trim()
  if (!target) return { kind: 'none' }
  if (/^(https?:|mailto:)/i.test(target)) return { kind: 'external', href: target }
  // Anything else with a scheme (javascript:, data:, file:) is not followed.
  if (/^[a-z][a-z0-9+.-]*:/i.test(target) || target.startsWith('//')) return { kind: 'none' }
  if (target.startsWith('#')) return { kind: 'help', doc: currentDoc, anchor: decodeURIComponent(target.slice(1)) }
  const chapter = /^(?:\.\/)?([A-Za-z0-9_-]+)\.md(?:#(.*))?$/.exec(target)
  if (chapter) return { kind: 'help', doc: chapter[1], anchor: decodeURIComponent(chapter[2] ?? '') }
  if (/^(?:\.\/)?imgs\/[A-Za-z0-9_./-]+$/.test(target) && !target.includes('..')) {
    return { kind: 'file', src: `${HELP_FILES}/${target.replace(/^\.\//, '')}` }
  }
  return { kind: 'none' }
}

/** The address of a place in the manual on the Help page. */
export function helpHref(doc: string, anchor = ''): string {
  return `/help?doc=${encodeURIComponent(doc)}${anchor ? `#${encodeURIComponent(anchor)}` : ''}`
}

/** "daily-use#starting-a-run" → its two parts. */
export function parseTarget(target: string): { doc: string; anchor: string } {
  const [doc, anchor = ''] = target.split('#')
  return { doc, anchor }
}

// ── The "?" of each page and of each settings section ────────────────────────

type HelpMap = { pages: Record<string, string>; dashboard: Record<string, string>; settings: Record<string, string> }
const MAP = helpMap as HelpMap

export const helpTargets = MAP

/**
 * Which part of the manual belongs to where the reader is: the page's path,
 * the Dashboard's view, the Settings section. The front page of the guides
 * where nothing more specific is known.
 */
export function helpFor(pathname: string | null | undefined, tab?: string | null, view?: string | null): string {
  const path = ((pathname || '/').replace(/\/+$/, '') || '/')
  if (path === '/dashboard') return MAP.dashboard[tab || 'overview'] ?? MAP.pages['/dashboard']
  if (path === '/settings') return (view && MAP.settings[view]) || MAP.pages['/settings']
  if (MAP.pages[path]) return MAP.pages[path]
  // A page under another (/logbook/run) reads its parent's help.
  const parent = Object.keys(MAP.pages).filter((p) => path.startsWith(p + '/')).sort((a, b) => b.length - a.length)[0]
  return parent ? MAP.pages[parent] : MAP.pages['/']
}

// ── Search ───────────────────────────────────────────────────────────────────

export type HelpHit = { doc: string; anchor: string; title: string; chapter: string; snippet: string; score: number }

/**
 * Sections that hold every word of the question, the best first: a word in
 * the heading counts more than one in the text, a chapter of the guides more
 * than one of the reference. Plain substring matching: the manual is small.
 */
export function search(index: HelpSection[], docs: HelpDoc[], query: string, limit = 20): HelpHit[] {
  const words = query.toLowerCase().split(/\s+/).filter((w) => w.length > 1)
  if (!words.length) return []
  const chapter = new Map(docs.map((d) => [d.id, d]))
  const phrase = query.toLowerCase().trim().replace(/\s+/g, ' ')
  const hits: HelpHit[] = []
  for (const section of index) {
    const title = section.title.toLowerCase()
    const text = section.text.toLowerCase()
    let score = 0
    let all = true
    for (const word of words) {
      const inTitle = title.includes(word)
      const inText = text.includes(word)
      if (!inTitle && !inText) { all = false; break }
      score += (inTitle ? 10 : 0) + (inText ? 1 + Math.min(3, text.split(word).length - 1) : 0)
    }
    if (!all) continue
    // A task named as on the screen ("Save to disk") beats its words scattered.
    if (words.length > 1 && phrase) score += title.includes(phrase) ? 20 : text.includes(phrase) ? 8 : 0
    const of = chapter.get(section.doc)
    if (of?.group === 'Guides') score += 5
    const at = Math.max(0, text.indexOf(words[0]) - 60)
    const snippet = (at > 0 ? '…' : '') + section.text.slice(at, at + 180).trim() + (section.text.length > at + 180 ? '…' : '')
    hits.push({ doc: section.doc, anchor: section.anchor, title: section.title,
                chapter: of?.title ?? section.doc, snippet, score })
  }
  return hits.sort((a, b) => b.score - a.score).slice(0, limit)
}
