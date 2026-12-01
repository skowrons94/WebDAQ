'use client'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
import { SystemStatus } from '@/components/system/system-status'

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function SystemPage() {
  return (
    <AuthGate>
      <Layout>
        <SystemStatus />
      </Layout>
    </AuthGate>
  )
}
