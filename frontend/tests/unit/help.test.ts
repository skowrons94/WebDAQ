// Help inside the program (src/lib/help.ts), checked against the real manual
// in doc/: every "?" opens a section that exists, every page and settings
// section has one, and the links between chapters lead somewhere.
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import {
  fromMyst, headings, helpFor, helpHref, helpTargets, parseTarget, plain, resolveLink, search, sectionMarkdown,
  sections, slugify, type HelpDoc, type HelpSection,
} from '@/lib/help'
// @ts-expect-error a plain script, without types
import { chapters } from '../../scripts/build-help.mjs'

const root = fileURLToPath(new URL('../../..', import.meta.url))
const read = (path: string) => readFileSync(`${root}/${path}`, 'utf8')

const listed: { id: string; group: string }[] = chapters(read('doc/index.rst'))
const markdown = new Map(listed.map((c) => [c.id, read(`doc/${c.id}.md`)]))
const index: HelpSection[] = listed.flatMap((c) => sections(c.id, markdown.get(c.id)!))
const docs: HelpDoc[] = listed.map((c) => ({ ...c, title: index.find((s) => s.doc === c.id)?.title ?? c.id }))
const exists = (target: string) => {
  const { doc, anchor } = parseTarget(target)
  return markdown.has(doc) && (anchor === '' || headings(markdown.get(doc)!).some((h) => h.anchor === anchor))
}

describe('the manual that is built into the pages', () => {
  it('is every chapter of index.rst, the guides first', () => {
    expect(listed.slice(0, 3).map((c) => c.id)).toEqual(['getting-started', 'daily-use', 'administration'])
    expect(listed.every((c) => c.group)).toBe(true)
    // Every chapter in doc/ is listed, so none is left out of the Help page.
    const files = readdirSync(`${root}/doc`).filter((n) => n.endsWith('.md')).map((n) => n.slice(0, -3)).sort()
    expect(listed.map((c) => c.id).sort()).toEqual(files)
  })
  it('gives each heading the anchor the published manual gives it', () => {
    expect(slugify('7. Updating an installation')).toBe('7-updating-an-installation')
    expect(slugify('Alerts: Telegram and Zulip')).toBe('alerts-telegram-and-zulip')
    expect(slugify('A board reads *Disconnected*')).toBe('a-board-reads-disconnected')
    expect(slugify('`stats.csv` has all-zero columns')).toBe('statscsv-has-all-zero-columns')
    expect(plain('The **Run** [page](x.md) and `code`')).toBe('The Run page and code')
    const twice = headings('# A\n## Same\ntext\n## Same\n```\n# not a heading\n```\n## Other')
    expect(twice.map((h) => h.anchor)).toEqual(['a', 'same', 'same-1', 'other'])
  })
})

describe('the "?" of each page', () => {
  const targets = [
    ...Object.entries(helpTargets.pages), ...Object.entries(helpTargets.dashboard),
    ...Object.entries(helpTargets.settings),
  ]
  it('opens a section that exists', () => {
    const missing = targets.filter(([, target]) => !exists(target)).map(([where, target]) => `${where} -> ${target}`)
    expect(missing).toEqual([])
  })
  it('is there for every page of the navigation', () => {
    const nav = read('frontend/src/components/app-nav.tsx')
    const hrefs = [...nav.matchAll(/href: '([^']+)'/g)].map((m) => m[1])
    expect(hrefs.length).toBeGreaterThan(12)
    for (const href of hrefs) {
      const [path, query = ''] = href.split('?')
      const tab = new URLSearchParams(query).get('tab')
      if (tab) expect(helpTargets.dashboard[tab], href).toBeTruthy()
      else expect(helpTargets.pages[path], href).toBeTruthy()
    }
  })
  it('is there for every page that exists', () => {
    const walk = (dir: string, at = ''): string[] => readdirSync(`${root}/frontend/src/app/${dir}`, { withFileTypes: true })
      .flatMap((e) => e.isDirectory() ? walk(`${dir}/${e.name}`, `${at}/${e.name}`)
        : e.name === 'page.tsx' ? [at || '/'] : [])
    const pages = walk('.').filter((p) => !p.startsWith('/auth') && !p.startsWith('/api') && p !== '/activity')
    expect(pages.length).toBeGreaterThan(10)
    for (const page of pages) expect(exists(helpFor(page)), page).toBe(true)
    for (const page of pages.filter((p) => p !== '/')) {
      expect(helpFor(page), `${page} has no help of its own`).not.toBe(helpTargets.pages['/'])
    }
  })
  it('is there for every section of Settings', () => {
    const settings = read('frontend/src/app/settings/page.tsx')
    const ids = [...settings.matchAll(/\{ id: '([^']+)', group:/g)].map((m) => m[1])
    expect(ids.length).toBeGreaterThan(10)
    expect(Object.keys(helpTargets.settings).sort()).toEqual([...ids].sort())
  })
  it('follows the reader: the path, the Dashboard view, the Settings section', () => {
    expect(helpFor('/dashboard', 'health')).toBe(helpTargets.dashboard.health)
    expect(helpFor('/dashboard', null)).toBe(helpTargets.dashboard.overview)
    expect(helpFor('/dashboard', 'no-such-view')).toBe(helpTargets.pages['/dashboard'])
    expect(helpFor('/settings', null, 'backups')).toBe('administration#backups')
    expect(helpFor('/settings', null, 'no-such-section')).toBe(helpTargets.pages['/settings'])
    expect(helpFor('/logbook/run/')).toBe(helpTargets.pages['/logbook/run'])
    expect(helpFor('/logbook/something/else')).toBe(helpTargets.pages['/logbook'])
    expect(helpFor('/nowhere')).toBe(helpTargets.pages['/'])
    expect(helpFor(null)).toBe(helpTargets.pages['/'])
  })
})

describe('links inside the manual', () => {
  it('lead to chapters and sections that exist', () => {
    const broken: string[] = []
    for (const [doc, text] of markdown) {
      for (const match of text.matchAll(/\]\(([^)\s]+)\)/g)) {
        const link = resolveLink(doc, match[1])
        if (link.kind === 'help' && !exists(link.anchor ? `${link.doc}#${link.anchor}` : link.doc)) {
          broken.push(`${doc}: ${match[1]}`)
        }
      }
    }
    expect(broken).toEqual([])
  })
  it('are told apart: a chapter, a picture, another site, nothing', () => {
    expect(resolveLink('usage', 'installation.md#accounts')).toEqual({ kind: 'help', doc: 'installation', anchor: 'accounts' })
    expect(resolveLink('usage', '#9-settings')).toEqual({ kind: 'help', doc: 'usage', anchor: '9-settings' })
    expect(resolveLink('welcome', 'imgs/dashboard.png')).toEqual({ kind: 'file', src: '/help-files/imgs/dashboard.png' })
    expect(resolveLink('welcome', 'https://example.org/x')).toEqual({ kind: 'external', href: 'https://example.org/x' })
    for (const bad of ['javascript:alert(1)', 'data:text/html,x', '//evil.example.org', 'imgs/../../secret', '../server/main.py', '', null]) {
      expect(resolveLink('usage', bad).kind, String(bad)).toBe('none')
    }
    expect(helpHref('daily-use', 'starting-a-run')).toBe('/help?doc=daily-use#starting-a-run')
    expect(helpHref('usage')).toBe('/help?doc=usage')
  })
})

describe('one section in the side panel', () => {
  const daily = markdown.get('daily-use')!
  it('is the heading and what belongs to it, sub-sections included', () => {
    const part = sectionMarkdown(daily, 'when-a-board-drops')
    expect(part.startsWith('## When a board drops')).toBe(true)
    expect(part).toContain('### A board is disconnected')
    expect(part).not.toContain('## Troubleshoot and System')
    expect(sectionMarkdown(daily, 'notes-of-a-run')).not.toContain('## Flagging runs')
  })
  it('is the whole chapter when the anchor is not one', () => {
    expect(sectionMarkdown(daily, '')).toBe(daily)
    expect(sectionMarkdown(daily, 'no-such-anchor')).toBe(daily)
  })
  it('shows a note of the manual as a note, not as code', () => {
    const shown = fromMyst('Before.\n\n```{note}\nKeep the switch on.\nAlways.\n```\n\nAfter.\n(label)=\n```python\nx = 1\n```')
    expect(shown).toContain('> **Note.**\n> Keep the switch on.\n> Always.')
    expect(shown).not.toContain('{note}')
    expect(shown).not.toContain('(label)=')
    expect(shown).toContain('```python\nx = 1\n```')
  })
})

describe('searching the manual', () => {
  it('finds the section, the guides first', () => {
    const hits = search(index, docs, 'flag run')
    expect(hits[0]).toMatchObject({ doc: 'daily-use', anchor: 'flagging-runs' })
    expect(search(index, docs, 'backup restore')[0].doc).toBe('administration')
    expect(search(index, docs, 'support bundle').some((h) => h.anchor === 'asking-for-help-the-support-bundle')).toBe(true)
  })
  it('wants every word, and says nothing for nothing', () => {
    expect(search(index, docs, 'board xyzzyplugh')).toEqual([])
    expect(search(index, docs, '')).toEqual([])
    expect(search(index, docs, ' a ')).toEqual([])
    expect(search(index, docs, 'the', 5).length).toBe(5)
  })
  it('shows where the word stands', () => {
    const hit = search(index, docs, 'overwrite')[0]
    expect(hit.snippet.toLowerCase()).toContain('overwrite')
    expect(hit.chapter).toBeTruthy()
  })
})

describe('the guides are written for any laboratory', () => {
  it('do not name one', () => {
    for (const id of ['getting-started', 'daily-use', 'administration']) {
      expect(markdown.get(id)!, id).not.toMatch(/luna/i)
    }
  })
})
