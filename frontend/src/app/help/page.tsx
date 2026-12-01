'use client'

import { Suspense } from 'react'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
import { HelpBrowser } from '@/components/help/help-browser'

// The chapter is in the address (?doc=…#section), so a place in the manual
// can be bookmarked and sent to a colleague; useSearchParams needs Suspense.
export default function HelpPage() {
  return (
    <AuthGate>
      <Layout>
        <Suspense fallback={null}>
          <HelpBrowser />
        </Suspense>
      </Layout>
    </AuthGate>
  )
}
