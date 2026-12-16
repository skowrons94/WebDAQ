'use client'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout'
import Link from 'next/link'
import ParamTuner from '@/components/param-tuner'
import { PageHeader } from '@/components/page-header'


function TunerPageContent() {

    return (
        <>
            <Layout>
                <PageHeader title="Parameter tuner" />
                <Link href="/tuner/agent" className="text-sm underline">Open adaptive tuner</Link>
                <ParamTuner />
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
