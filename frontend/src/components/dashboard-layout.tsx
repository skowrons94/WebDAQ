import React, { useEffect, useRef, useState } from 'react'
import {
    BellRing,
    CircleUser,
    Cog,
    Gauge,
    LineChart,
    Menu,
    Search,
    SlidersHorizontal,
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
    CommandDialog,
    CommandEmpty,
    CommandGroup,
    CommandInput,
    CommandItem,
    CommandList,
    CommandSeparator,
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
import { NotificationBell } from '@/components/notification-bell'
import { ActiveAlarms } from '@/components/alarms/active-alarms'
import { useDashboardTabStore } from '@/store/dashboard-tab-store'
import { Sheet, SheetClose, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet"
import dynamic from 'next/dynamic'
import { useIsPhone } from '@/hooks/use-is-phone'
import { NavList, SideNav, useActiveItem, useVisibleGroups } from '@/components/app-nav'

// Phones only, so desktops never download it.
const RunBar = dynamic(() => import('@/components/run-bar').then((m) => m.RunBar), { ssr: false })
import { ServerDot } from '@/components/server-status'
import { HelpButton } from '@/components/help/help-panel'
import { helpFor } from '@/lib/help'
import { useSystemHealthPolling } from '@/store/system-health-store'
import { usePathname } from 'next/navigation'
import { RunStatusIndicator } from '@/components/run-status-indicator'

/**
 * ``fullHeight``: on wide screens (xl) the page gets exactly the window below
 * the header, without the footer, and scrolls inside its own panels — for an
 * editor that fills the screen (Analysis). Below xl it scrolls as any page.
 */
export function Layout({ children, fullHeight = false }: { children: React.ReactNode; fullHeight?: boolean }) {
    const clearToken = useAuthStore((state) => state.clearToken)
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
    const navGroups = useVisibleGroups()

    // The "?" in the header opens the part of the manual about where the
    // reader is: this page, or this view of the Dashboard (lib/help-map.json).
    // Each section of Settings has its own "?" next to its name.
    const pathname = usePathname()
    const dashboardTab = useDashboardTabStore((state) => state.tab)
    const helpTarget = helpFor(pathname, dashboardTab)

    // Whether the server's own checks found something red (the System page):
    // asked here once, for the dot before the experiment's name.
    useSystemHealthPolling()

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
            {/* Left, where you are: the program, the experiment with the DAQ
                server's dot (its menu says what the dot means), Search. Right,
                the run, then Help, the bell and the account. The right-hand
                group never shrinks: the experiment name does. On a phone
                Search and Help are in the menu sheet; the theme is under
                Settings → Appearance. */}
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
                            <HelpButton target={helpTarget} label="Help for this page" />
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
                {experimentName
                    ? <ExperimentSwitcher name={experimentName} canSwitch={account.isInstallationAdmin} />
                    : <ServerDot className="ml-1" />}
                <Button variant="ghost" size="icon" onClick={() => setOpen(true)}
                        className="hidden h-8 w-8 shrink-0 text-muted-foreground hover:text-foreground sm:inline-flex"
                        aria-label="Search" title="Search (Ctrl K)">
                    <Search className="h-4 w-4" />
                </Button>
                {demo.simulated && demoBanner.dismissed && (
                    <span className="shrink-0 rounded-sm border border-warning/50 bg-warning/10 px-1.5 text-xs font-medium"
                          title="Simulated data">Simulated</span>
                )}
                <div className="ml-auto flex shrink-0 items-center gap-1.5 sm:gap-2">
                    <CommandDialog open={open} onOpenChange={setOpen}>
                        <CommandInput placeholder="Search" />
                        <CommandList>
                            <CommandEmpty>No results</CommandEmpty>
                            {/* The menu's pages, as the sidebar offers them. */}
                            {navGroups.map((group) => (
                                <React.Fragment key={group.title}>
                                    <CommandGroup heading={group.title}>
                                        {group.items.map((item) => (
                                            <CommandItem key={item.href}
                                                         onSelect={() => item.tab ? goToTab(item.tab) : go(item.href)}>
                                                <item.icon className="mr-2 h-4 w-4" />
                                                <span>{item.label}</span>
                                            </CommandItem>
                                        ))}
                                    </CommandGroup>
                                    <CommandSeparator />
                                </React.Fragment>
                            ))}
                            <CommandGroup heading="Settings">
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
                    <RunStatusIndicator className="max-md:hidden" />
                    <span className="mx-1 hidden h-5 w-px bg-border md:block" aria-hidden="true" />
                    {/* Below sm it is in the menu sheet: the header must fit a phone. */}
                    <HelpButton target={helpTarget} about={activeItem?.label} className="hidden sm:inline-flex" />
                    {/* The alarms that are on now; nothing when there are none. */}
                    <ActiveAlarms />
                    {/* What the DAQ did while nobody was watching. Never hidden. */}
                    <NotificationBell />
                    <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                            <Button variant="ghost" size="icon"
                                    className="h-8 w-8 shrink-0 rounded-full bg-secondary text-xs font-semibold text-secondary-foreground">
                                {account.username ? initials(account.username) : <CircleUser className="h-5 w-5" />}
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

/** The account button's letters: "luna" → "LU", "anna.rossi" → "AR". */
function initials(username: string): string {
    const parts = username.split(/[\s._-]+/).filter(Boolean)
    return (parts.length > 1 ? parts[0][0] + parts[1][0] : username.slice(0, 2)).toUpperCase()
}
