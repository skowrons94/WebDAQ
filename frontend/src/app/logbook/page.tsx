'use client'

import { AuthGate } from '@/components/auth-gate'
import { Layout } from '@/components/dashboard-layout';
import {Logbook} from '@/components/logbook-table/logbook-page';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { LogbookTimeline } from '@/components/logbook/timeline';
import { ElogPanel } from '@/components/elog/elog-panel';
import { PageHeader } from '@/components/page-header';
import { useSite } from '@/store/site-store';
import { ExportsPanel } from '@/components/export/exports-panel';
import { useEffect, useState } from 'react';
import { useAccount } from '@/hooks/use-account';


function LogbookPageContent() {
    const site = useSite()
    // Viewers may download exports; only administrators import an ELOG.
    const { role } = useAccount()
    // The tab can be named in the address (?tab=exports), so that a link from
    // a dialog lands on it. Read after the page is there: this page is also
    // built as a static file.
    const [tab, setTab] = useState('timeline')
    useEffect(() => {
        const asked = new URLSearchParams(window.location.search).get('tab')
        if (asked && ['timeline', 'runs', 'exports', 'elog'].includes(asked)) setTab(asked)
    }, [])

    return (
        <>
            <Layout>
                <PageHeader title="Logbook" />
                {/* The timeline of entries and runs first; the table of runs
                    WebDAQ records itself; and the group's ELOG server, where
                    the laboratory uses one. */}
                <Tabs value={tab} onValueChange={setTab} className="space-y-4">
                    <TabsList>
                        <TabsTrigger value="timeline">Timeline</TabsTrigger>
                        <TabsTrigger value="runs">Runs</TabsTrigger>
                        <TabsTrigger value="exports">{role === 'admin' ? 'Export, import' : 'Exports'}</TabsTrigger>
                        {site.has('elog') && <TabsTrigger value="elog">ELOG</TabsTrigger>}
                    </TabsList>
                    <TabsContent value="timeline">
                        <LogbookTimeline />
                    </TabsContent>
                    <TabsContent value="runs">
                        <Logbook />
                    </TabsContent>
                    <TabsContent value="exports">
                        <ExportsPanel />
                    </TabsContent>
                    {site.has('elog') && (
                        <TabsContent value="elog">
                            <ElogPanel />
                        </TabsContent>
                    )}
                </Tabs>
            </Layout>
        </>
    )
}

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function LogbookPage() {
    return (
        <AuthGate>
            <LogbookPageContent />
        </AuthGate>
    )
}
