'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { ChevronDown, Loader2, Search, X } from 'lucide-react'

import { Input } from '@/components/ui/input'
import { EmptyState } from '@/components/ui/empty-state'
import { PageHeader } from '@/components/page-header'
import { headings, helpHref, search, sections, type HelpDoc, type HelpSection } from '@/lib/help'
import { HelpMarkdown } from '@/components/help/help-markdown'
import { loadChapter, useChapter, useManifest } from '@/components/help/use-help'

/**
 * The Help page: the manual that comes with the program, chapter by chapter,
 * with a search over all of it. The chapters are the files of doc/ — the same
 * text as the published manual, read from this computer.
 */
export function HelpBrowser() {
  const router = useRouter()
  const manifest = useManifest()
  const docs: HelpDoc[] = useMemo(() => (manifest ? manifest.docs : []), [manifest])
  const asked = useSearchParams().get('doc')
  const doc = asked && docs.some((d) => d.id === asked) ? asked : docs[0]?.id ?? null
  const markdown = useChapter(doc)
  const [anchor, setAnchor] = useState('')
  const [query, setQuery] = useState('')
  const [index, setIndex] = useState<HelpSection[] | null>(null)
  const [chaptersOpen, setChaptersOpen] = useState(false)

  // The section is the address's #…: read after mounting (the page is static
  // HTML first), and again when it changes.
  useEffect(() => {
    const read = () => setAnchor(decodeURIComponent(window.location.hash.replace(/^#/, '')))
    read()
    window.addEventListener('hashchange', read)
    return () => window.removeEventListener('hashchange', read)
  }, [])

  // Scroll once the chapter is on the page: the browser's own jump to #…
  // happened before there was anything to jump to.
  useEffect(() => {
    if (typeof markdown !== 'string') return
    const frame = requestAnimationFrame(() => {
      const target = anchor ? document.getElementById(anchor) : null
      if (target) target.scrollIntoView({ block: 'start' })
      else window.scrollTo({ top: 0 })
    })
    return () => cancelAnimationFrame(frame)
  }, [doc, anchor, markdown])

  // The search reads every chapter once, the first time something is typed:
  // some twenty small files that are already on this computer.
  useEffect(() => {
    if (!query.trim() || index || !docs.length) return
    let current = true
    Promise.all(docs.map((d) => loadChapter(d.id).then((text) => sections(d.id, text)).catch(() => [])))
      .then((all) => { if (current) setIndex(all.flat()) })
    return () => { current = false }
  }, [query, index, docs])

  const go = useCallback((to: string, at = '') => {
    setQuery('')
    setChaptersOpen(false)
    setAnchor(at)
    router.push(helpHref(to, at))
  }, [router])

  const hits = useMemo(() => (index && query.trim() ? search(index, docs, query) : []), [index, docs, query])
  const groups = useMemo(() => Array.from(new Set(docs.map((d) => d.group))), [docs])
  const inPage = useMemo(
    () => (typeof markdown === 'string' ? headings(markdown).filter((h) => h.level === 2) : []), [markdown])

  if (manifest === null) {
    return <><PageHeader title="Help" /><EmptyState icon={Loader2} title="Loading the manual…" /></>
  }
  if (manifest === false || !docs.length) {
    return (
      <>
        <PageHeader title="Help" />
        <EmptyState title="The manual did not come with these pages">
          The pages were built without the <code className="font-mono">doc</code> directory. Build them again from a
          complete checkout (<code className="font-mono">python scripts/standalone.py setup</code>), or read the
          files in <code className="font-mono">doc/</code> of the installation.
        </EmptyState>
      </>
    )
  }

  const searching = query.trim().length > 0

  return (
    <>
      <PageHeader title="Help" description="The manual that comes with the program. It is read from this computer: no internet is needed." />
      <div className="grid items-start gap-6 lg:grid-cols-[260px_minmax(0,1fr)]">
        <div className="space-y-4 lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] lg:overflow-y-auto lg:pr-1">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" aria-hidden="true" />
            <Input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search the manual"
              aria-label="Search the manual"
              className="pl-8 pr-8"
            />
            {query && (
              <button type="button" onClick={() => setQuery('')} aria-label="Clear the search"
                      className="absolute right-2 top-2.5 text-muted-foreground hover:text-foreground">
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
          {/* On a phone the list of chapters folds away under the chapter's name. */}
          <button
            type="button"
            aria-expanded={chaptersOpen}
            onClick={() => setChaptersOpen((o) => !o)}
            className="flex w-full items-center justify-between gap-2 rounded-md border px-3 py-2 text-left text-sm lg:hidden"
          >
            <span className="min-w-0 truncate"><span className="font-medium">Chapter: </span>{docs.find((d) => d.id === doc)?.title}</span>
            <ChevronDown className={`h-4 w-4 shrink-0 transition-transform ${chaptersOpen ? 'rotate-180' : ''}`} aria-hidden="true" />
          </button>
          <nav aria-label="Chapters of the manual" className={`gap-4 lg:grid ${chaptersOpen ? 'grid' : 'hidden'}`}>
            {groups.map((group) => (
              <div key={group} className="grid gap-0.5">
                <p className="px-2 pb-1 text-xs font-semibold text-muted-foreground">{group}</p>
                {docs.filter((d) => d.group === group).map((d) => (
                  <a
                    key={d.id}
                    href={helpHref(d.id)}
                    aria-current={d.id === doc && !searching ? 'page' : undefined}
                    onClick={(e) => { e.preventDefault(); go(d.id) }}
                    className={`rounded-md px-2 py-1.5 text-sm transition-colors pointer-coarse:py-2.5 ${
                      d.id === doc && !searching ? 'bg-primary/10 font-medium text-primary'
                        : 'text-muted-foreground hover:bg-muted hover:text-foreground'}`}
                  >
                    {d.title}
                  </a>
                ))}
              </div>
            ))}
          </nav>
        </div>

        <div className="min-w-0 max-w-3xl">
          {searching ? (
            <div aria-live="polite">
              <h2 className="mb-3 text-lg font-semibold">
                {index === null ? 'Searching…' : hits.length ? `${hits.length} ${hits.length === 1 ? 'place' : 'places'} for “${query.trim()}”` : `Nothing for “${query.trim()}”`}
              </h2>
              {index !== null && !hits.length && (
                <p className="text-sm text-muted-foreground">Try fewer or other words: every word has to be in the same section.</p>
              )}
              <ul className="space-y-2">
                {hits.map((hit) => (
                  <li key={`${hit.doc}#${hit.anchor}`}>
                    <a
                      href={helpHref(hit.doc, hit.anchor)}
                      onClick={(e) => { e.preventDefault(); go(hit.doc, hit.anchor) }}
                      className="block rounded-md border px-3 py-2 hover:bg-muted"
                    >
                      <span className="block text-sm font-medium">{hit.title}</span>
                      <span className="block text-xs text-muted-foreground">{hit.chapter}</span>
                      {hit.snippet && <span className="mt-1 block text-sm text-muted-foreground">{hit.snippet}</span>}
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          ) : markdown === null ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading…</p>
          ) : markdown === false ? (
            <EmptyState title="This chapter is not there">Choose another from the list.</EmptyState>
          ) : (
            <>
              {inPage.length > 2 && (
                <nav aria-label="In this chapter" className="mb-4 rounded-md border bg-muted/30 px-3 py-2 text-sm">
                  <p className="mb-1 text-xs font-semibold text-muted-foreground">In this chapter</p>
                  <ul className="flex flex-wrap gap-x-4 gap-y-1">
                    {inPage.map((heading) => (
                      <li key={heading.anchor}>
                        <a href={helpHref(doc!, heading.anchor)} onClick={(e) => { e.preventDefault(); go(doc!, heading.anchor) }}
                           className="text-primary underline-offset-2 hover:underline">{heading.title}</a>
                      </li>
                    ))}
                  </ul>
                </nav>
              )}
              <HelpMarkdown doc={doc!} markdown={markdown} onNavigate={go} />
            </>
          )}
        </div>
      </div>
    </>
  )
}
