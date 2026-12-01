'use client'

import { AuthGate } from '@/components/auth-gate'
import { Suspense, useEffect, useRef } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { Layout } from '@/components/dashboard-layout';
import { PageHeader } from '@/components/page-header';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { VisualizationSettings } from '@/components/visualization-settings';
import { CurrentModuleSettings } from '@/components/current-module-settings';
import { NotificationSettings } from '@/components/notification-settings';
import { ElogSettings } from '@/components/elog/elog-settings';
import { MonitoringSettings } from '@/components/monitoring-settings';
import { MyAccountSettings, UsersSettings } from '@/components/account-settings';
import { RunFieldsSettings } from '@/components/run-fields-settings';
import { LogbookTypesSettings } from '@/components/logbook/types-settings';
import { ExperimentInfoSettings } from '@/components/experiment-info-settings';
import { InstallationSettings } from '@/components/installation-settings';
import { BackupSettings } from '@/components/backup-settings';
import { ExperimentsSettings } from '@/components/experiments-settings';
import { AccessSettings } from '@/components/access-settings';
import { DemoSettings } from '@/components/demo-settings';
import { RepositorySettings } from '@/components/export/repository-settings';
import { DriverSettings } from '@/components/driver-settings';
import { useSite, type SiteModule } from '@/store/site-store';
import { useAccount } from '@/hooks/use-account';
import { HelpButton } from '@/components/help/help-panel';
import { helpFor } from '@/lib/help';


// The sections, grouped by what they are about. Each says in one line what
// it is for, so the list reads as a map rather than a row of names.
// module: only where the laboratory uses that module (Settings → Installation).
// adminOnly: a matter of the installation — listed, and reachable by its link,
// only for an administrator of the installation, not for someone who
// administers this experiment alone (the server refuses everyone else whatever
// the page shows).
const ALL_SECTIONS: { id: string; group: string; label: string; description: string; Component: React.ComponentType; adminOnly?: boolean; module?: SiteModule }[] = [
    { id: 'run-parameters', group: 'Experiment', label: 'Run types and parameters',
      description: 'The kinds of run, and what is recorded with each besides its name', Component: RunFieldsSettings },
    { id: 'logbook-entries', group: 'Experiment', label: 'Logbook entries',
      description: 'The kinds of entry the logbook tells apart, and how large an attachment may be', Component: LogbookTypesSettings },
    { id: 'experiment-description', group: 'Experiment', label: 'Experiment description',
      description: 'Who took the data, under what licence, and the identifier runs refer to', Component: ExperimentInfoSettings },
    { id: 'access', group: 'Experiment', label: 'Access',
      description: 'Who may open this experiment, and as what', Component: AccessSettings },
    { id: 'demo', group: 'Experiment', label: 'Demo mode',
      description: 'Try the program with a simulated board and beam, without hardware', Component: DemoSettings },
    { id: 'current', group: 'Hardware', label: 'Current module',
      description: 'The picoammeter that measures the beam current and charge', Component: CurrentModuleSettings },
    { id: 'drivers', group: 'Hardware', label: 'Digitizer drivers',
      description: 'The kinds of board this installation can read, and plug-in files for your own hardware',
      Component: DriverSettings, adminOnly: true },
    { id: 'monitoring', group: 'Services', label: 'Monitoring (trends, Grafana)',
      description: 'Where rates and beam current are written, metrics read, and alerts evaluated', Component: MonitoringSettings, module: 'monitoring' },
    { id: 'elog', group: 'Services', label: 'Logbook (ELOG)',
      description: 'Where run entries are posted', Component: ElogSettings, module: 'elog' },
    { id: 'repository', group: 'Services', label: 'Data repository (Zenodo)',
      description: 'Where runs are deposited to get a DOI, and how long exports are kept', Component: RepositorySettings },
    { id: 'notifications', group: 'Alerts', label: 'Notifications',
      description: 'Who is told, and how, when something goes wrong', Component: NotificationSettings },
    { id: 'appearance', group: 'Interface', label: 'Appearance',
      description: 'Theme, and which views the dashboard offers', Component: VisualizationSettings },
    { id: 'account', group: 'Accounts', label: 'My account',
      description: 'Who is logged in here, their password, and their API tokens for scripts', Component: MyAccountSettings },
    { id: 'users', group: 'Accounts', label: 'Users',
      description: 'Who can log in, and what each of them may do', Component: UsersSettings, adminOnly: true },
    { id: 'installation', group: 'Installation', label: 'Name, modules and template',
      description: 'The name, the modules this laboratory uses, and what a new experiment starts with',
      Component: InstallationSettings, adminOnly: true },
    { id: 'experiments', group: 'Installation', label: 'Experiments',
      description: 'The experiments on this computer: make a new one, open another, archive',
      Component: ExperimentsSettings, adminOnly: true },
    { id: 'backups', group: 'Installation', label: 'Backups',
      description: 'Copies of the run database, the settings and the run records, and how to restore one',
      Component: BackupSettings, adminOnly: true },
]
// Sections that were merged into another; old links and bookmarks land there.
const RENAMED: Record<string, string> = { graphite: 'monitoring', grafana: 'monitoring' }

function SettingsPageContent() {
    const router = useRouter();
    const { isInstallationAdmin } = useAccount();
    const site = useSite();
    const SECTIONS = ALL_SECTIONS.filter((s) => (!s.adminOnly || isInstallationAdmin) && (!s.module || site.has(s.module)));
    const GROUPS = Array.from(new Set(SECTIONS.map((s) => s.group)));
    // The section lives in the URL (?view=…) and nowhere else, so a reload
    // keeps it and the browser's Back goes from a section to the list on a
    // phone, which shows either the list or one section, like a phone's own
    // settings app. Deep links (the command palette, links between sections)
    // open a section the same way.
    const viewParam = useSearchParams().get('view');
    const view = viewParam ? (RENAMED[viewParam] ?? viewParam) : null;
    const picked = !!view && SECTIONS.some((s) => s.id === view);
    const activeView = picked ? view! : 'current';
    // Whether this page pushed the section's history entry: then "All
    // settings" is the same as Back; after a reload or a deep link there is
    // nothing of ours to go back to, and the entry is replaced instead.
    const pushed = useRef(false);

    useEffect(() => {
        // The boards are set up under Setup → Boards; old links still land there.
        if (viewParam === 'boards') router.replace('/board');
    }, [router, viewParam]);

    const selectView = (id: string) => {
        if (id === view) return;
        // On a desktop the list stays beside the section: picking another is
        // not a step to go back from.
        const wide = window.matchMedia?.('(min-width: 768px)').matches;
        if (wide) {
            router.replace(`/settings?view=${id}`, { scroll: false });
        } else {
            pushed.current = true;
            router.push(`/settings?view=${id}`);
        }
    };

    const showList = () => {
        if (pushed.current) {
            pushed.current = false;
            router.back();
        } else {
            router.replace('/settings');
        }
    };

    const current = SECTIONS.find((s) => s.id === activeView) ?? SECTIONS[0];
    const Content = current.Component;

    return (
        <Layout>
            <PageHeader
                title="Settings"
                description="Instruments, services, notifications and how the pages look. The boards are set up under Boards and DAQ settings."
            />
            <div className="grid items-start gap-6 md:grid-cols-[220px_minmax(0,1fr)] lg:grid-cols-[260px_minmax(0,1fr)]">
                <nav aria-label="Settings sections" className={`gap-4 md:grid ${picked ? 'hidden' : 'grid'}`}>
                    {GROUPS.map((g) => (
                        <div key={g} className="grid gap-1">
                            <p className="px-2 text-xs font-semibold text-muted-foreground">{g}</p>
                            {SECTIONS.filter((s) => s.group === g).map((s) => {
                                const on = current.id === s.id
                                return (
                                    <button
                                        key={s.id}
                                        type="button"
                                        aria-current={on ? 'page' : undefined}
                                        onClick={() => selectView(s.id)}
                                        className={`flex items-center gap-2 rounded-md px-2 py-2 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:min-h-14 max-md:border max-md:bg-card ${
                                            on ? 'md:bg-primary/10' : 'hover:bg-muted'}`}
                                    >
                                        <span className="min-w-0 flex-1">
                                            <span className={`block text-sm font-medium ${on ? 'md:text-primary' : ''}`}>{s.label}</span>
                                            <span className="block text-xs text-muted-foreground">{s.description}</span>
                                        </span>
                                        <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground md:hidden" aria-hidden="true" />
                                    </button>
                                )
                            })}
                        </div>
                    ))}
                </nav>
                {/* min-w-0: a wide child (a table, a long path) scrolls
                    inside its own box instead of pushing the page sideways. */}
                <section aria-labelledby="settings-section-title" className={`min-w-0 gap-4 md:grid ${picked ? 'grid' : 'hidden'}`}>
                    <div>
                        <button
                            type="button"
                            onClick={showList}
                            className="-ml-1 mb-2 inline-flex min-h-11 items-center gap-1 rounded-md px-1 text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:hidden"
                        >
                            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
                            All settings
                        </button>
                        <div className="flex items-center gap-1">
                            <h2 id="settings-section-title" className="text-lg font-semibold">{current.label}</h2>
                            <HelpButton target={helpFor('/settings', null, current.id)} about={current.label} />
                        </div>
                        <p className="text-sm text-muted-foreground">{current.description}</p>
                    </div>
                    <div className="grid min-w-0 gap-6">
                        <Content />
                    </div>
                </section>
            </div>
        </Layout>
    )
}

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function SettingsPage() {
    return (
        <AuthGate>
            <Suspense fallback={null}>
                <SettingsPageContent />
            </Suspense>
        </AuthGate>
    )
}
