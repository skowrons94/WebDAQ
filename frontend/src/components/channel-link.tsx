'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'

import { channelHref, type ChannelSelection, type ChannelView } from '@/lib/channel-links'
import { useDashboardTabStore } from '@/store/dashboard-tab-store'

/**
 * A link to a board's or a channel's view (rates, health, spectrum) that
 * arrives with that board and channel selected. The Dashboard does not
 * remount for a new query string, so the view and the selection are set in
 * its store as well as in the address (the address keeps it bookmarkable).
 */
export function ChannelLink({ view, selection, className, title, children }: {
  view: ChannelView
  selection: ChannelSelection
  className?: string
  title?: string
  children: React.ReactNode
}) {
  const router = useRouter()
  const setTab = useDashboardTabStore((s) => s.setTab)
  const setSelection = useDashboardTabStore((s) => s.setSelection)
  const href = channelHref(view, selection)
  return (
    <Link
      href={href}
      className={className}
      title={title}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return
        e.preventDefault()
        setSelection(selection)
        setTab(view)
        router.push(href)
        window.scrollTo({ top: 0 })
      }}
    >
      {children}
    </Link>
  )
}
