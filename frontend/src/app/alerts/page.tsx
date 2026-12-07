'use client'

import Link from 'next/link'
import { BellRing, ChevronRight } from 'lucide-react'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
import GrafanaAlertManager from '@/components/grafana-alert-manager'
import { AlarmCenter } from '@/components/alarms/alarm-center'
import { PageHeader } from '@/components/page-header'
import { StatusBadge } from '@/components/ui/status-badge'
import { useAlertingHealth } from '@/hooks/use-alerting-health'
import { useSite } from '@/store/site-store'

/**
 * The built-in alerts (board failure, beam current, Telegram/Zulip) are set up
 * in Settings → Notifications, not here: this page is Grafana's. Say so at the
 * top, with whether they are watching, so nobody concludes from an empty or
 * unreachable Grafana that nothing is watching the run.
 */
function BuiltInNotificationsCard() {
  const { known, watching, destinations, enabledRules, undeliverableRules, problems } = useAlertingHealth()
  const state = !known ? 'unknown' : problems.length ? 'warning' : 'running'
  const label = !known ? 'Checking…' : !watching ? 'Not watching' : problems.length ? problems[0].title : 'Watching'
  return (
    <Link
      href={problems[0]?.href ?? "/settings?view=notifications"}
      className="mb-4 flex min-h-11 items-start gap-3 rounded-lg border bg-card p-4 hover:bg-muted/50"
    >
      <BellRing className="mt-0.5 h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">Alarm rules and delivery</span>
          <StatusBadge state={state} label={label} />
        </div>
        {known && (
          <p className="mt-0.5 text-sm text-muted-foreground">
            {/* Where the rules go, not merely which destinations are set up:
                a rule naming only one that is off reaches nobody. */}
            {enabledRules} rule{enabledRules === 1 ? '' : 's'} on
            {!destinations.length ? ', no destination'
              : undeliverableRules === 0 ? `, sent to ${destinations.join(' and ')}`
              : undeliverableRules === enabledRules ? `, none sent to ${destinations.join(' or ')}`
              : `, ${enabledRules - undeliverableRules} sent to ${destinations.join(' and ')}`}.
          </p>
        )}
      </div>
      <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
    </Link>
  )
}

function AlertsPageContent() {
  const site = useSite()

  return (
    <Layout>
      <div className="max-w-4xl mx-auto">
        <PageHeader title="Alerts" />
        <AlarmCenter />
        <BuiltInNotificationsCard />
        {/* Grafana is part of the monitoring module: an installation without it has no such rules. */}
        {site.has('monitoring') && (
          <>
            <h2 className="mb-2 mt-8 text-lg font-semibold">Grafana alert rules</h2>
            <p className="mb-3 text-sm text-muted-foreground">Separate from the alarms above.</p>
            <GrafanaAlertManager />
          </>
        )}
      </div>
    </Layout>
  )
}

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function AlertsPage() {
    return (
        <AuthGate>
            <AlertsPageContent />
        </AuthGate>
    )
}
