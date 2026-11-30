'use client'

import { useEffect, useState } from 'react'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
import ActivityLog from '@/components/activity-log'
import AuditTrail from '@/components/audit-trail'
import { PageHeader } from '@/components/page-header'
import { useAccount } from '@/hooks/use-account'

// Two histories live here. "Alerts and recovery" is what the DAQ did by
// itself and what to press about it; "Who did what" is what people asked of
// it, by account (the audit trail). The second is for operators and
// administrators: a viewer is not shown the switch (and the server refuses).
type View = 'alerts' | 'audit'

const VIEWS: { value: View; label: string }[] = [
  { value: 'alerts', label: 'Alerts and recovery' },
  { value: 'audit', label: 'Who did what' },
]

function TroubleshootPageContent() {
  const { canOperate } = useAccount()
  const [view, setView] = useState<View>('alerts')

  // /troubleshoot?view=audit opens the second view (a run's History links
  // here). Read after mounting: the page is static HTML first.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get('view') === 'audit') setView('audit')
  }, [])

  const choose = (next: View) => {
    setView(next)
    // In the address, so a reload and a shared link keep the view.
    const url = new URL(window.location.href)
    if (next === 'audit') url.searchParams.set('view', 'audit')
    else url.searchParams.delete('view')
    window.history.replaceState(window.history.state, '', url)
  }

  const switcher = canOperate ? (
    <div className="flex overflow-hidden rounded-lg border" role="group" aria-label="Which history">
      {VIEWS.map((v) => (
        <button key={v.value} type="button" onClick={() => choose(v.value)} aria-pressed={view === v.value}
                className={`px-3 py-1.5 text-xs font-medium transition-colors ${
                  view === v.value ? 'bg-primary text-primary-foreground'
                                   : 'text-muted-foreground hover:text-foreground'}`}>
          {v.label}
        </button>
      ))}
    </div>
  ) : null

  return (
    <Layout>
      {view === 'audit' && canOperate ? (
        <div className="space-y-4">
          <PageHeader title="Troubleshoot" actions={switcher} />
          <AuditTrail />
        </div>
      ) : (
        <ActivityLog headerActions={switcher} />
      )}
    </Layout>
  )
}

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function TroubleshootPage() {
    return (
        <AuthGate>
            <TroubleshootPageContent />
        </AuthGate>
    )
}
