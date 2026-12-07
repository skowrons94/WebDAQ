import React, { useEffect, useRef, useState } from 'react'
import {
    Activity,
    AlertTriangle,
    HeartPulse,
    AudioWaveform,
    BarChart3,
    BellRing,
    ChevronDown,
    CircleUser,
    Cog,
    Cpu,
    Database,
    FlaskConical,
    Gauge,
    LineChart,
    Menu,
    PlayCircle,
    Power,
    Search,
    SlidersHorizontal,
    StopCircle,
    GitMerge,
    GitBranch,
} from "lucide-react"
import Link from "next/link"
import {
    DropdownMenu,
    DropdownMenuContent,
    DropdownMenuItem,
    DropdownMenuLabel,
    DropdownMenuSeparator,
    DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
    Command,
    CommandDialog,
    CommandEmpty,
    CommandGroup,
    CommandInput,
    CommandItem,
    CommandList,
    CommandSeparator,
    CommandShortcut,
} from "@/components/ui/command"
import { Input } from "@/components/ui/input"
import { Button } from "@/components/ui/button"
import useAuthStore from '@/store/auth-store'
import { useAccount } from '@/hooks/use-account'
import { headerExperiment } from '@/lib/experiments'
import { ExperimentSwitcher } from '@/components/experiment-switcher'
import { useSite } from '@/store/site-store'
import { getServerVersion } from '@/lib/api'
import { SiteLogo } from '@/components/site-logo'
import { useDemo } from '@/store/demo-store'
import { useNotificationReminderDismissal } from '@/hooks/use-notification-reminder-dismissal'
import { useRouter } from 'next/navigation'
import { ModeToggle } from '@/components/ui/mode-toggle'
import { NotificationBell } from '@/components/notification-bell'
import { ActiveAlarms } from '@/components/alarms/active-alarms'
import { useDashboardTabStore } from '@/store/dashboard-tab-store'
import { Sheet, SheetClose, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet"
import dynamic from 'next/dynamic'
import { useIsPhone } from '@/hooks/use-is-phone'
import { NavList, SideNav, useActiveItem } from '@/components/app-nav'

// Phones only, so desktops never download it.
const RunBar = dynamic(() => import('@/components/run-bar').then((m) => m.RunBar), { ssr: false })
import { ServerStatus } from '@/components/server-status'
import { HelpButton } from '@/components/help/help-panel'
import { helpFor } from '@/lib/help'
import { headerProblem } from '@/lib/diagnostics'
import { useSystemHealth, useSystemHealthPolling } from '@/store/system-health-store'
import { usePathname } from 'next/navigation'
import { RunStatusIndicator } from '@/components/run-status-indicator'

/**
 * ``fullHeight``: on wide screens (xl) the page gets exactly the window below
 * the header, without the footer, and scrolls inside its own panels — for an
 * editor that fills the screen (Analysis). Below xl it scrolls as any page.
 */
export function Layout({ children, fullHeight = false }: { children: React.ReactNode; fullHeight?: boolean }) {
    const clearToken = useAuthStore((state) => state.clearToken)
    const defaultPassword = useAuthStore((state) => state.defaultPassword)
    const account = useAccount()
    const experimentName = headerExperiment(account.experiment)
    const site = useSite()
    const demo = useDemo()
    // The banner can be put away; the header then keeps a small "Simulated" mark.
    const demoBanner = useNotificationReminderDismissal('demo-banner')
    const router = useRouter()
    const setDashboardTab = useDashboardTabStore((state) => state.setTab)
    const [open, setOpen] = useState(false)
    // The version that runs, in the footer of every page: what to quote when
    // asking for help. Asked once; a server that does not say shows none.
    const [version, setVersion] = useState<string | null>(null)
    useEffect(() => {
        let current = true
        getServerVersion().then((said) => { if (current) setVersion(said) })
        return () => { current = false }
    }, [])
    const [menuOpen, setMenuOpen] = useState(false)
    const menuButtonRef = useRef<HTMLButtonElement>(null)
    // Closing the menu to open Search: focus goes to the search box, not back
    // to the menu button.
    const toSearch = useRef(false)
    const phone = useIsPhone()

    const activeItem = useActiveItem()

    // The "?" in the header opens the part of the manual about where the
    // reader is: this page, or this view of the Dashboard (lib/help-map.json).
    // Each section of Settings has its own "?" next to its name.
    const pathname = usePathname()
    const dashboardTab = useDashboardTabStore((state) => state.tab)
    const helpTarget = helpFor(pathname, dashboardTab)

    // Whether the server's own checks found something red (the System page):
    // asked here once for the whole header.
    useSystemHealthPolling()
    const systemProblem = headerProblem(useSystemHealth((state) => state.summary))

    // "<Page> · <installation name>" in the browser tab, so a row of tabs in the control
    // room can be told apart.
    useEffect(() => {
        document.title = activeItem ? `${activeItem.label} · ${site.name}` : site.name
    }, [activeItem, site.name])

    // Ctrl+K (⌘K on a Mac) opens Search from anywhere, as the button hints.
    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
                e.preventDefault()
                setOpen((o) => !o)
            }
        }
        window.addEventListener('keydown', onKey)
        return () => window.removeEventListener('keydown', onKey)
    }, [])

    const handleLogout = () => {
        clearToken()
        router.push('/')
    }

    // Navigate from the command palette and close it.
    const goToTab = (tab: string) => {
        setDashboardTab(tab)
        setOpen(false)
        router.push('/dashboard')
    }

    const go = (href: string) => {
        setOpen(false)
        router.push(href)
    }


    return (
        // Bottom padding below md leaves room for the fixed run bar.
        <div className={`flex min-h-screen w-full flex-col pb-[4.75rem] md:pb-0 ${fullHeight ? 'xl:h-dvh xl:overflow-hidden' : ''}`}>
            {/* Keyboard users jump past the header and nav. */}
            <a
                href="#main"
                className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-[100] focus:rounded-md focus:bg-background focus:px-3 focus:py-2 focus:shadow"
            >
                Skip to content
            </a>
            {/* Below lg: menu, logo, run state, bell, account — nothing else, so
                the bell and the run state are never pushed off a phone screen
                (the right-hand group never shrinks: the experiment name does).
                Search, server status and the theme live in the menu sheet. */}
            <header className="sticky top-0 z-50 flex h-16 items-center gap-2 border-b bg-background/80 px-3 backdrop-blur-sm sm:gap-3 md:px-6">
                <Sheet open={menuOpen} onOpenChange={setMenuOpen}>
                    <SheetTrigger asChild>
                        <Button
                            ref={menuButtonRef}
                            variant="outline"
                            size="icon"
                            className="shrink-0 lg:hidden"
                        >
                            <Menu className="h-5 w-5" />
                            <span className="sr-only">Open navigation menu</span>
                        </Button>
                    </SheetTrigger>
                    <SheetContent
                        side="left"
                        className="flex w-[18rem] flex-col gap-6 overflow-y-auto sm:w-[20rem]"
                        // Focus starts on the first page in the menu, and goes
                        // back to the menu button when it closes.
                        onOpenAutoFocus={(e) => {
                            e.preventDefault()
                            const sheet = e.currentTarget as HTMLElement | null
                            const link = sheet?.querySelector<HTMLElement>('a[aria-current="page"]')
                                ?? sheet?.querySelector<HTMLElement>('nav a')
                            link?.focus()
                        }}
                        onCloseAutoFocus={(e) => {
                            if (toSearch.current) { toSearch.current = false; e.preventDefault(); return }
                            e.preventDefault()
                            menuButtonRef.current?.focus()
                        }}
                    >
                        <SheetTitle className="flex items-center gap-2 text-lg font-semibold">
                            <SiteLogo className="h-7 w-7" />
                            {site.name}
                        </SheetTitle>
                        <NavList wrap={(link, key) => <SheetClose asChild key={key}>{link}</SheetClose>} />
                        <div className="grid gap-3 border-t pt-4">
                            <Button
                                variant="outline"
                                className="justify-start"
                                onClick={() => { toSearch.current = true; setMenuOpen(false); setOpen(true) }}
                            >
                                <Search className="mr-2 h-4 w-4" />
                                Search…
                            </Button>
                            <div className="flex items-center justify-between gap-2">
                                <span className="text-sm text-muted-foreground">Theme</span>
                                <ModeToggle />
                            </div>
                            <HelpButton target={helpTarget} label="Help for this page" />
                            <div className="rounded-md border">
                                <ServerStatus showLabel />
                            </div>
                        </div>
                    </SheetContent>
                </Sheet>
                <Link
                    href="/dashboard"
                    className="flex shrink-0 items-center gap-2 text-base font-semibold pointer-coarse:min-h-11 pointer-coarse:min-w-11"
                    aria-label={`${site.name} dashboard`}
                >
                    <SiteLogo className="h-7 w-7" />
                    <span className="hidden sm:inline">{site.name}</span>
                </Link>
                {/* Which experiment this is: always shown, at every width —
                    one server can be sent from one experiment to another
                    (Settings → Experiments), and a run must not be started
                    in the wrong one. */}
                {experimentName && (account.isInstallationAdmin ? (
                    <ExperimentSwitcher name={experimentName} />
                ) : (
                    <span
                        className="min-w-0 max-w-[40vw] shrink truncate border-l pl-2 text-base font-semibold text-foreground sm:pl-3 lg:max-w-[22rem]"
                        title={`Experiment: ${experimentName}`}
                    >
                        <span className="sr-only">Experiment: </span>
                        {experimentName}
                    </span>
                ))}
                {demo.simulated && demoBanner.dismissed && (
                    <span className="shrink-0 rounded-sm border border-warning/50 bg-warning/10 px-1.5 text-xs font-medium"
                          title="Simulated data">Simulated</span>
                )}
                <div className="ml-auto flex shrink-0 items-center gap-1.5 sm:gap-2">
                    <Button
                        variant="outline"
                        size="icon"
                        className="hidden lg:inline-flex xl:hidden"
                        onClick={() => setOpen(true)}
                        aria-label="Search"
                        title="Search (Ctrl K)"
                    >
                        <Search className="h-4 w-4" />
                    </Button>
                    <Button
                        variant="outline"
                        className="hidden xl:inline-flex"
                        onClick={() => setOpen(true)}
                    >
                        <Search className="mr-2 h-4 w-4" />
                        Search…
                        <kbd className="pointer-events-none ml-3 rounded border bg-muted px-1.5 font-mono text-[10px] text-muted-foreground">Ctrl K</kbd>
                    </Button>
                    <CommandDialog open={open} onOpenChange={setOpen}>
                        <CommandInput placeholder="Search" />
                        <CommandList>
                            <CommandEmpty>No results</CommandEmpty>
                            <CommandGroup heading="Pages">
                                <CommandItem onSelect={() => go('/dashboard')}>
                                    <BarChart3 className="mr-2 h-4 w-4" />
                                    <span>Overview</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/logbook')}>
                                    <FlaskConical className="mr-2 h-4 w-4" />
                                    <span>Logbook</span>
                                </CommandItem>
                                {site.has('analysis') && (
                                <CommandItem onSelect={() => go('/analysis')}>
                                    <GitBranch className="mr-2 h-4 w-4" />
                                    <span>Analysis workflows</span>
                                </CommandItem>
                                )}
                                <CommandItem onSelect={() => go('/slow-control')}>
                                    <Gauge className="mr-2 h-4 w-4" />
                                    <span>Slow control</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/board')}>
                                    <Cpu className="mr-2 h-4 w-4" />
                                    <span>Boards</span>
                                </CommandItem>
                                {site.has('monitoring') && (
                                <CommandItem onSelect={() => go('/stats')}>
                                    <LineChart className="mr-2 h-4 w-4" />
                                    <span>Monitored trends</span>
                                </CommandItem>
                                )}
                                <CommandItem onSelect={() => go('/troubleshoot')}>
                                    <BellRing className="mr-2 h-4 w-4" />
                                    <span>Troubleshoot</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/alerts')}>
                                    <AlertTriangle className="mr-2 h-4 w-4" />
                                    <span>Alerts</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/system')}>
                                    <HeartPulse className="mr-2 h-4 w-4" />
                                    <span>System status</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/help')}>
                                    <Search className="mr-2 h-4 w-4" />
                                    <span>Help</span>
                                </CommandItem>
                            </CommandGroup>
                            <CommandSeparator />
                            <CommandGroup heading="Visualization">
                                <CommandItem onSelect={() => goToTab('histograms')}>
                                    <BarChart3 className="mr-2 h-4 w-4" />
                                    <span>Histograms</span>
                                </CommandItem>
                                <CommandItem onSelect={() => goToTab('runstats')}>
                                    <Activity className="mr-2 h-4 w-4" />
                                    <span>Channel rates</span>
                                </CommandItem>
                                <CommandItem onSelect={() => goToTab('health')}>
                                    <HeartPulse className="mr-2 h-4 w-4" />
                                    <span>Board health</span>
                                </CommandItem>
                                <CommandItem onSelect={() => goToTab('waveforms')}>
                                    <AudioWaveform className="mr-2 h-4 w-4" />
                                    <span>Waveforms</span>
                                </CommandItem>
                                {site.has('coincidences') && (
                                <CommandItem onSelect={() => goToTab('coincidences')}>
                                    <GitMerge className="mr-2 h-4 w-4" />
                                    <span>Coincidences</span>
                                </CommandItem>
                                )}
                            </CommandGroup>
                            <CommandSeparator />
                            <CommandGroup heading="Settings">
                                <CommandItem onSelect={() => go('/board')}>
                                    <Cpu className="mr-2 h-4 w-4" />
                                    <span>Boards</span>
                                </CommandItem>
                                {site.has('monitoring') && (
                                <CommandItem onSelect={() => go('/settings?view=monitoring')}>
                                    <LineChart className="mr-2 h-4 w-4" />
                                    <span>Monitoring</span>
                                </CommandItem>
                                )}
                                <CommandItem onSelect={() => go('/settings?view=current')}>
                                    <Gauge className="mr-2 h-4 w-4" />
                                    <span>Current monitors</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/settings?view=notifications')}>
                                    <BellRing className="mr-2 h-4 w-4" />
                                    <span>Notifications</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/settings?view=appearance')}>
                                    <SlidersHorizontal className="mr-2 h-4 w-4" />
                                    <span>Appearance</span>
                                </CommandItem>
                                <CommandItem onSelect={() => go('/settings')}>
                                    <Cog className="mr-2 h-4 w-4" />
                                    <span>Open settings</span>
                                </CommandItem>
                            </CommandGroup>
                        </CommandList>
                    </CommandDialog>
                    {/* On a phone the bar at the bottom shows the run. */}
                    <div className="max-md:hidden"><RunStatusIndicator /></div>
                    {/* Below lg the server indicator is in the menu sheet; a
                        red check still shows here, as a mark that leads to
                        the System page. */}
                    {systemProblem && (
                        <Link
                            href="/system"
                            title={systemProblem.titles}
                            data-system-problems-link
                            className="inline-flex h-6 min-w-6 shrink-0 items-center justify-center rounded-full bg-destructive px-1.5 text-xs font-semibold text-destructive-foreground lg:hidden pointer-coarse:h-8 pointer-coarse:min-w-8"
                        >
                            !<span className="sr-only"> {systemProblem.text}</span>
                        </Link>
                    )}
                    <div className="hidden lg:block">
                        <ServerStatus />
                    </div>
                    {/* Below sm it is in the menu sheet: the header must fit a phone. */}
                    <HelpButton target={helpTarget} about={activeItem?.label} className="hidden sm:inline-flex" />
                    {/* The alarms that are on now; nothing when there are none. */}
                    <ActiveAlarms />
                    {/* What the DAQ did while nobody was watching. Never hidden. */}
                    <NotificationBell />
                    {/* Below xl the theme is under Settings → Appearance (the header must fit at 1024). */}
                    <div className="hidden xl:block">
                        <ModeToggle />
                    </div>
                    <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                            <Button variant="secondary" size="icon" className="shrink-0 rounded-full">
                                <CircleUser className="h-5 w-5" />
                                <span className="sr-only">Account menu</span>
                            </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                            <DropdownMenuLabel>
                                {account.username ?? 'My account'}
                                {account.role && (
                                    <span className="block text-xs font-normal text-muted-foreground">
                                        {account.isInstallationAdmin ? 'Administrator' : account.role === 'admin' ? 'Experiment administrator' : account.role === 'viewer' ? 'Viewer' : 'Operator'}
                                    </span>
                                )}
                            </DropdownMenuLabel>
                            <DropdownMenuSeparator />
                            <DropdownMenuItem onClick={() => router.push('/settings?view=account')}>My account</DropdownMenuItem>
                            {account.isInstallationAdmin && (
                                <DropdownMenuItem onClick={() => router.push('/settings?view=users')}>Users</DropdownMenuItem>
                            )}
                            <DropdownMenuItem onClick={() => router.push('/settings')}>Settings</DropdownMenuItem>
                            <DropdownMenuSeparator />
                            <DropdownMenuItem onClick={handleLogout}>Log out</DropdownMenuItem>
                        </DropdownMenuContent>
                    </DropdownMenu>
                </div>
            </header>
            <div className={`flex flex-1 ${fullHeight ? 'xl:min-h-0' : ''}`}>
                <SideNav />
                <div className={`flex min-w-0 flex-1 flex-col ${fullHeight ? 'xl:min-h-0' : ''}`}>
                    {/* On every page, for as long as it is true: nothing taken
                        here is a measurement. Quiet, but never hidden. */}
                    {demo.simulated && !demoBanner.dismissed && (
                        <p role="status" className="border-b border-warning/40 bg-warning/10 px-4 py-1 text-xs md:px-8">
                            <span className="font-semibold">{demo.enabled ? 'Demo mode' : 'Test mode'}. Simulated data.</span>
                            {demo.enabled && account.isExperimentAdmin && (
                                <>{' '}<Link href="/settings?view=demo" className="underline underline-offset-2">Settings</Link></>
                            )}
                            {demoBanner.canDismiss && (
                                <>{' · '}<button type="button" onClick={demoBanner.dismiss}
                                                className="underline underline-offset-2">Hide</button></>
                            )}
                        </p>
                    )}
                    {defaultPassword && (
                        <p role="alert" className="border-b border-warning/40 bg-warning/10 px-4 py-2 text-sm md:px-8">
                            This account has the default password, which is public.{' '}
                            <Link href="/settings?view=account" className="font-medium underline underline-offset-2">Change it</Link>.
                        </p>
                    )}
                    {account.role === 'viewer' && (
                        <p className="border-b bg-muted/40 px-4 py-1.5 text-xs text-muted-foreground md:px-8">
                            Read-only account
                        </p>
                    )}
                    <main id="main" tabIndex={-1} className={`flex-1 px-4 pt-4 outline-none md:px-8 md:pt-6 ${fullHeight ? 'xl:flex xl:min-h-0 xl:flex-col xl:pb-4' : ''}`}>
                        {children}
                    </main>
                    <footer className={`mt-auto flex h-16 items-center justify-center bg-background text-sm text-muted-foreground ${fullHeight ? 'xl:hidden' : ''}`}>
                        <span>
                            {site.name}{site.organisation ? ` · ${site.organisation}` : ''}
                            {version ? <span data-webdaq-version> · version {version}</span> : null}
                        </span>
                    </footer>
                </div>
            </div>
            {phone && <RunBar />}
        </div>
    )
}
