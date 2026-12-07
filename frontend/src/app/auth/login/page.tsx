'use client';

import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { AuthForm, type AuthFormValues } from '@/components/auth-form';
import { getAuthStatus, login, setupFirstAdmin, type Session } from '@/lib/api';
import useAuthStore from '@/store/auth-store';
import { useToast } from '@/components/ui/use-toast';
import { safeNextPath } from '@/lib/safe-redirect';
import { useSite } from '@/store/site-store';
import { SiteLogo } from '@/components/site-logo';
import { ServerGate } from '@/components/server-gate';
import { RegisterForm } from '@/components/register-form';

/** What the server said, for a refusal it worded for the person at the screen. */
const said = (error: unknown): string | undefined =>
    (error as { response?: { data?: { message?: string } } })?.response?.data?.message;

export default function LoginPage() {
    const router = useRouter();
    const setToken = useAuthStore((state) => state.setToken);
    const setDefaultPassword = useAuthStore((state) => state.setDefaultPassword);
    const { toast } = useToast();
    const site = useSite();
    // Where to go after logging in, and whether we arrived here because a
    // session ran out. Read from the URL on the client, so no Suspense boundary
    // is needed around useSearchParams.
    const [next, setNext] = useState('/dashboard');
    const [expired, setExpired] = useState(false);
    // A new installation has no account: the page then creates the first
    // administrator instead of asking for a login nobody has.
    const [setup, setSetup] = useState<{ required: boolean; code: boolean }>({ required: false, code: false });
    // Making one's own account, where the installation allows it.
    const [registering, setRegistering] = useState(false);
    const canRegister = !setup.required && site.registration !== 'off';

    useEffect(() => { document.title = site.name; }, [site.name]);

    useEffect(() => {
        const params = new URLSearchParams(window.location.search);
        setExpired(params.get('expired') === '1');
        // Same-site paths only, so a crafted link cannot bounce someone
        // somewhere else once they have logged in (lib/safe-redirect.ts).
        setNext(safeNextPath(params.get('next'), window.location.origin));
    }, []);

    // Asked again every few seconds: a server that was away when the page
    // opened answers once it is back.
    useEffect(() => {
        let stopped = false;
        const ask = async () => {
            try {
                const status = await getAuthStatus();
                if (!stopped) setSetup({ required: status.setup_required, code: status.setup_code_required });
            } catch {
                /* the server does not answer: the page says so as a whole (ServerGate) */
            }
        };
        ask();
        const timer = window.setInterval(ask, 3000);
        return () => { stopped = true; window.clearInterval(timer); };
    }, []);

    const enter = (session: Session) => {
        setToken(session.token);
        setDefaultPassword(!!session.default_password);
        // An administrator who has just created the installation's only
        // account is walked through setting it up (the setup guide; adding
        // the other accounts is one of its steps).
        router.push(session.setup_guide ? '/setup' : setup.required ? '/settings?view=users' : next);
    };

    const handleLogin = async (data: AuthFormValues) => {
        try {
            const response = await login(data.username, data.password);
            enter(response.data as Session);
        } catch (error) {
            // Only the message: the error object carries the request, password included.
            console.error('Login error:', (error as Error)?.message ?? 'unknown error');
            const status = (error as { response?: { status?: number } })?.response?.status;
            // A refused password and a server that never answered call for
            // different things: typing again, or waiting for the connection.
            toast({
                title: !status ? 'No connection to the DAQ server'
                    : status === 429 ? 'Too many attempts'
                    : status === 401 ? 'Wrong user name or password'
                    : (error as { response?: { data?: { code?: string } } })?.response?.data?.code === 'pending' ? 'Waiting for approval'
                    : 'Not logged in',
                description: !status ? 'Try again once the server answers.'
                    : status === 401 ? undefined
                    : said(error),
                variant: 'destructive',
            });
        }
    };

    const handleSetup = async (data: AuthFormValues) => {
        try {
            enter(await setupFirstAdmin(data.username, data.password, data.setupCode || undefined));
        } catch (error) {
            console.error('Setup error:', (error as Error)?.message ?? 'unknown error');
            const status = (error as { response?: { status?: number } })?.response?.status;
            // 409: someone else created it in the meantime — this is a login page again.
            if (status === 409) setSetup({ required: false, code: false });
            toast({
                title: 'Administrator not created',
                description: said(error) ?? 'No answer from the DAQ server.',
                variant: 'destructive',
            });
        }
    };

    return (
        <ServerGate>
        <main className="flex min-h-screen items-center justify-center px-4 py-8">
            <div className="w-full max-w-md">
                {site.logo && (
                    <div className="mb-3 flex justify-center">
                        <SiteLogo className="h-16 w-auto max-w-[12rem]" />
                    </div>
                )}
                <p className="mb-1 text-center text-sm font-semibold text-primary">
                    {site.name}
                </p>
                {site.organisation && (
                    <p className="mb-1 text-center text-xs text-muted-foreground">{site.organisation}</p>
                )}
                <h1 className="mb-6 text-center text-2xl font-bold">
                    {setup.required ? 'Create the administrator' : registering && canRegister ? 'Create an account' : 'Log in'}
                </h1>
                {setup.required && (
                    <p className="mb-4 rounded-md border bg-muted/30 p-3 text-sm">
                        No accounts yet. This first account is the administrator.
                    </p>
                )}
                {expired && !setup.required && (
                    <p className="mb-4 rounded-md border border-warning/40 bg-warning/10 p-3 text-center text-sm">
                        Your session ended. Runs keep going.
                    </p>
                )}
                {setup.required
                    ? <AuthForm key="setup" onSubmit={handleSetup} type="setup" askSetupCode={setup.code} />
                    : registering && canRegister
                        ? <RegisterForm approval={site.registration === 'approval'} onSession={enter} onBack={() => setRegistering(false)} />
                        : <>
                            <AuthForm key="login" onSubmit={handleLogin} type="login" />
                            {canRegister && (
                                <p className="mt-4 text-center text-sm text-muted-foreground">
                                    No account? <button type="button" className="font-medium text-primary underline underline-offset-2"
                                                        onClick={() => setRegistering(true)}>Create one</button>
                                </p>
                            )}
                          </>}
            </div>
        </main>
        </ServerGate>
    );
}
