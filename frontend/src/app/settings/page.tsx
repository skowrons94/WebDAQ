'use client'

import { AuthGate } from '@/components/auth-gate'
import { Suspense, useEffect, useRef } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { ViewerReadOnly } from '@/components/viewer-read-only'
import { Layout } from '@/components/dashboard-layout';
import { PageHeader } from '@/components/page-header';
import { ChevronLeft, ChevronRight, FlaskConical, Globe, Lock, Monitor, UserRound } from 'lucide-react';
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
import { DemoSettings } from '@/components/demo-settings';
import { RepositorySettings } from '@/components/export/repository-settings';
import { DriverSettings } from '@/components/driver-settings';
import { useSite, type SiteModule } from '@/store/site-store';
import { useAccount } from '@/hooks/use-account';
import { HelpButton } from '@/components/help/help-panel';
import { helpFor } from '@/lib/help';
import { headerExperiment } from '@/lib/experiments';
import {
    SETTINGS_SECTIONS, editNote, scopeText, sectionFromView, sectionGroups, visibleSections, type SettingsScope,
} from '@/lib/settings-sections';


// What each section shows. The list itself — names, groups, scope, who may
// change what — is in lib/settings-sections.ts.
const COMPONENTS: Record<string, React.ComponentType> = {
    'run-parameters': RunFieldsSettings,
    'logbook-entries': LogbookTypesSettings,
    'experiment-description': ExperimentInfoSettings,
    demo: DemoSettings,
    current: CurrentModuleSettings,
    drivers: DriverSettings,
    monitoring: MonitoringSettings,
    elog: ElogSettings,
    repository: RepositorySettings,
    notifications: NotificationSettings,
    appearance: VisualizationSettings,
    account: MyAccountSettings,
    users: UsersSettings,
    installation: InstallationSettings,
    experiments: ExperimentsSettings,
    backups: BackupSettings,
}

const SCOPE_ICON: Record<SettingsScope, typeof Globe> = {
    experiment: FlaskConical, installation: Globe, browser: Monitor, account: UserRound,
}

function SettingsPageContent() {
    const router = useRouter();
    const account = useAccount();
    const site = useSite();
    const SECTIONS = visibleSections(SETTINGS_SECTIONS, {
        isInstallationAdmin: account.isInstallationAdmin,
        hasModule: (m) => site.has(m as SiteModule),
    });
    const GROUPS = sectionGroups(SECTIONS);
    // The section lives in the URL (?view=…) and nowhere else, so a reload
    // keeps it and the browser's Back goes from a section to the list on a
    // phone, which shows either the list or one section, like a phone's own
    // settings app. Deep links (the command palette, links between sections)
    // open a section the same way.
    const viewParam = useSearchParams().get('view');
    const view = sectionFromView(viewParam, SECTIONS);
    const picked = view !== null;
    const activeView = view ?? 'current';
    // Whether this page pushed the section's history entry: then "All
    // settings" is the same as Back; after a reload or a deep link there is
    // nothing of ours to go back to, and the entry is replaced instead.
    const pushed = useRef(false);

    useEffect(() => {
        // The boards are set up under DAQ → Boards; old links still land there.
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
    const Content = COMPONENTS[current.id];
    const ScopeIcon = SCOPE_ICON[current.scope];
    const note = editNote(current.editBy, account);

    return (
        <Layout>
            <PageHeader title="Settings" className="[&_h1]:text-2xl" />
            <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-6 md:grid-cols-[192px_minmax(0,1fr)] lg:grid-cols-[216px_minmax(0,1fr)]">
                {/* A compact index: one line per section, in labelled groups.
                    On a phone it is the whole page until a section is picked,
                    so there each line also says what is set there. */}
                <nav aria-label="Settings sections"
                     className={`gap-4 md:sticky md:top-4 md:grid md:gap-3 md:border-r md:pr-3 ${picked ? 'hidden' : 'grid'}`}>
                    {GROUPS.map(({ group, sections }) => (
                        <div key={group} role="group" aria-labelledby={`settings-group-${group}`} className="grid gap-0.5">
                            <p id={`settings-group-${group}`} className="mb-1 flex items-center gap-2 px-2 text-xs font-semibold uppercase tracking-widest text-muted-foreground">
                                {group}
                                <span className="h-px flex-1 bg-border" aria-hidden="true" />
                            </p>
                            {sections.map((s) => {
                                const on = current.id === s.id
                                return (
                                    <button
                                        key={s.id}
                                        type="button"
                                        aria-current={on ? 'page' : undefined}
                                        onClick={() => selectView(s.id)}
                                        title={s.summary}
                                        className={`flex items-center gap-2 rounded-sm px-2 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:min-h-12 max-md:border max-md:bg-card max-md:py-2 md:min-h-8 md:py-1 md:pl-3 ${
                                            on ? 'md:bg-primary/10 md:font-medium md:text-primary' : 'hover:bg-muted'}`}
                                    >
                                        <span className="min-w-0 flex-1">
                                            <span className="block text-sm">{s.label}</span>
                                            <span className="block text-xs text-muted-foreground md:hidden">{s.summary}</span>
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
                <section aria-labelledby="settings-section-title" className={`min-w-0 grid-cols-[minmax(0,1fr)] gap-4 md:grid ${picked ? 'grid' : 'hidden'}`}>
                    <div className="space-y-1.5 border-b pb-3">
                        <button
                            type="button"
                            onClick={showList}
                            className="-ml-1 mb-1 inline-flex min-h-11 items-center gap-1 rounded-sm px-1 text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:hidden"
                        >
                            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
                            All settings
                        </button>
                        <div className="flex items-center gap-1">
                            <h2 id="settings-section-title" className="text-lg font-semibold">{current.label}</h2>
                            <HelpButton target={helpFor('/settings', null, current.id)} about={current.label} />
                        </div>
                        {/* Where a change here lands, before any control: an
                            installation's template, its accounts or another
                            experiment are not this experiment. */}
                        <p className="flex text-sm">
                            <span className="inline-flex min-w-0 items-center gap-1.5 rounded-sm border px-1.5 py-0.5 text-xs font-medium"
                                  data-testid="settings-scope">
                                <ScopeIcon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                                <span className="min-w-0 break-words">
                                    {scopeText(current.scope, {
                                        experiment: headerExperiment(account.experiment),
                                        username: account.username,
                                    })}
                                </span>
                            </span>
                        </p>
                        {note && (
                            <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                                <Lock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                                {note}
                            </p>
                        )}
                    </div>
                    {/* [&>*]:min-w-0: a grid item is as wide as its widest
                        unbreakable line otherwise (a long folder path). */}
                    <div className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-6 [&>*]:min-w-0 [&>fieldset>*]:min-w-0">
                        <ViewerReadOnly disabled={!!note}><Content /></ViewerReadOnly>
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
