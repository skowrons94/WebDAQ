'use client'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
import ParamTuner from '@/components/param-tuner'
import { ViewerReadOnly } from '@/components/viewer-read-only'
import { PageHeader } from '@/components/page-header'


function TunerPageContent() {

    return (
        <>
            <Layout>
                <PageHeader title="Parameter tuner" />
                <ViewerReadOnly><ParamTuner /></ViewerReadOnly>
            </Layout>
        </>
    )
}

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function TunerPage() {
    return (
        <AuthGate>
            <TunerPageContent />
        </AuthGate>
    )
}
