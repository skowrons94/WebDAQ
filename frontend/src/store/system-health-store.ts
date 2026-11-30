import { useEffect } from 'react'
import { create } from 'zustand'

import { getDiagnosticsSummary } from '@/lib/api'
import type { DiagnosticSummary } from '@/lib/diagnostics'
import useAuthStore from '@/store/auth-store'

/**
 * Whether the server's own checks (the System page) found something red: asked
 * once a minute by the page layout, read by the server indicator in the header
 * and by the small mark that stands in for it on a phone. One question for
 * all of them; the server answers it from a report it keeps for some seconds.
 */
type SystemHealth = { summary: DiagnosticSummary | null; set: (summary: DiagnosticSummary | null) => void }

export const useSystemHealth = create<SystemHealth>((set) => ({
  summary: null,
  set: (summary) => set({ summary }),
}))

const POLL_MS = 60_000

/** Mounted once, by the layout of the pages that have a session. */
export function useSystemHealthPolling() {
  const token = useAuthStore((s) => s.token)
  const set = useSystemHealth((s) => s.set)
  useEffect(() => {
    if (!token) { set(null); return }
    let current = true
    const ask = () => getDiagnosticsSummary()
      .then((data) => { if (current) set(data) })
      // A server that does not answer is the server indicator's to report.
      .catch(() => { if (current) set(null) })
    ask()
    const timer = setInterval(ask, POLL_MS)
    return () => { current = false; clearInterval(timer) }
  }, [token, set])
}
