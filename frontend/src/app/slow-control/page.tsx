'use client'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
import { SlowControlPage } from '@/components/slow-control/slow-control-page'

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx).
export default function SlowControl() {
  return (
    <AuthGate>
      <Layout>
        <SlowControlPage />
      </Layout>
    </AuthGate>
  )
}
