'use client'

import { AuthGate } from '@/components/auth-gate'
import { SetupGuide } from '@/components/setup-guide/setup-guide'

// The setup guide of a new installation (components/setup-guide). Outside
// the dashboard's layout on purpose: one thing at a time on the screen.
// AuthGate: only after hydration and only with a session.
export default function SetupPage() {
  return (
    <AuthGate>
      <SetupGuide />
    </AuthGate>
  )
}
