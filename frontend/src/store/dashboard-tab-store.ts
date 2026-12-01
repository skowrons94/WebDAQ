import { create } from 'zustand'

/**
 * Which Dashboard tab is showing.
 *
 * It lives outside the page because the command palette has to be able to jump
 * to a tab from anywhere — including from the Dashboard itself, where pushing
 * /dashboard?tab=… changes the URL without remounting the page, so a query-param
 * effect never runs and the entry looked broken.
 */
import type { ChannelSelection } from '@/lib/channel-links'

interface DashboardTabState {
  tab: string
  setTab: (tab: string) => void
  /** The board/channel a link asked to show (?board=&channel=, lib/channel-links.ts):
   *  the view that opens reads it to preselect, so a channel followed from
   *  the overview arrives selected. Null when nothing was asked. */
  selection: ChannelSelection | null
  setSelection: (selection: ChannelSelection | null) => void
}

export const useDashboardTabStore = create<DashboardTabState>()((set) => ({
  tab: 'overview',
  setTab: (tab) => set({ tab }),
  selection: null,
  setSelection: (selection) => set({ selection }),
}))
