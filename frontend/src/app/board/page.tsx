'use client';

import { AuthGate } from '@/components/auth-gate'
import { Board } from '@/components/board'
import { ViewerReadOnly } from '@/components/viewer-read-only'
import { Layout } from '@/components/dashboard-layout';

function BoardPageContent() {
    
    return (
        <Layout>
            {/* The heading, with its add action, is the Board component's. */}
            <ViewerReadOnly><Board /></ViewerReadOnly>
        </Layout>
    );
}

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function BoardPage() {
    return (
        <AuthGate>
            <BoardPageContent />
        </AuthGate>
    )
}
