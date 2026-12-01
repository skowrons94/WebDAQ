'use client'

import { useEffect, useState } from 'react'

import { HELP_FILES, type HelpManifest } from '@/lib/help'

// The manual is plain files that come with the pages (scripts/build-help.mjs):
// fetched once per visit and kept, since it only changes with a new build.
const chapters = new Map<string, Promise<string>>()
let manifest: Promise<HelpManifest> | null = null

export function loadManifest(): Promise<HelpManifest> {
  manifest ??= fetch(`${HELP_FILES}/manifest.json`)
    .then((res) => { if (!res.ok) throw new Error(String(res.status)); return res.json() as Promise<HelpManifest> })
    .catch((e) => { manifest = null; throw e })
  return manifest
}

export function loadChapter(id: string): Promise<string> {
  if (!/^[A-Za-z0-9_-]+$/.test(id)) return Promise.reject(new Error('not a chapter'))
  let pending = chapters.get(id)
  if (!pending) {
    pending = fetch(`${HELP_FILES}/${id}.md`)
      .then((res) => { if (!res.ok) throw new Error(String(res.status)); return res.text() })
      .catch((e) => { chapters.delete(id); throw e })
    chapters.set(id, pending)
  }
  return pending
}

/** One chapter: its Markdown, `null` while loading, `false` when it is not there. */
export function useChapter(id: string | null): string | null | false {
  const [state, setState] = useState<{ id: string | null; text: string | null | false }>({ id, text: null })
  useEffect(() => {
    if (!id) return
    let current = true
    setState({ id, text: null })
    loadChapter(id)
      .then((text) => { if (current) setState({ id, text }) })
      .catch(() => { if (current) setState({ id, text: false }) })
    return () => { current = false }
  }, [id])
  return state.id === id ? state.text : null
}

export function useManifest(): HelpManifest | null | false {
  const [state, setState] = useState<HelpManifest | null | false>(null)
  useEffect(() => {
    let current = true
    loadManifest().then((m) => { if (current) setState(m) }).catch(() => { if (current) setState(false) })
    return () => { current = false }
  }, [])
  return state
}
