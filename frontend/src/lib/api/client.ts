// The one API client: the server's address, the login on every request,
// what an expired session or a refused change does, live data, error helpers.
import axios from 'axios';
import { sessionGone } from '@/lib/request-error';
import { LiveCache } from '@/lib/live';
import useAuthStore, { currentToken } from '@/store/auth-store';
import { toast } from '@/components/ui/use-toast';
import { noteRequestFailed, setProbeAddress } from '@/store/server-link-store';

// The address of the DAQ server, as built in (NEXT_PUBLIC_API_URL). Built as
// localhost, it only means "the machine this page comes from": a phone or a
// laptop opening the page by the PC's name or IP must not look for the server
// on itself, so there the page's own host is used, on the configured port.
function apiBase(): string | undefined {
    const configured = process.env.NEXT_PUBLIC_API_URL;
    if (!configured || typeof window === 'undefined') return configured;
    try {
        const url = new URL(configured);
        const loopback = ['localhost', '127.0.0.1', '::1', '[::1]'];
        const page = window.location.hostname;
        if (loopback.includes(url.hostname) && !loopback.includes(page)) {
            url.hostname = page;
            return url.toString().replace(/\/$/, '');
        }
    } catch {
        /* not a URL: use it as it is */
    }
    return configured;
}

const api = axios.create({
    baseURL: apiBase(),
});

/** The full address of something the DAQ server serves by itself (an image). */
export const serverAddress = (path: string): string => `${apiBase() ?? ''}${path}`;

// Live data (spectra, traces, rates): through one shared cache and one
// request per moment (lib/live.ts, server/app/routes/live.py).
export const live = new LiveCache((items) => api.post('/live', { items }).then((res) => res.data.items));
export const spectrum = { pausable: true } as const


// Where the pages ask "is the DAQ server there" (store/server-link-store.ts).
setProbeAddress(serverAddress('/api/server-control'));

api.interceptors.request.use((config) => {
    const token = currentToken();
    if (token) {
        config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
});

// A session can still end: WEBDAQ_SESSION_HOURS, a password change, an account
// deactivated (server/config.py).
// Every polling component then starts getting 401s, and because most of them
// swallow their errors to survive a brief server hiccup, the page just stops
// updating — it looks like the DAQ has died. Catch it centrally: drop the dead
// token and send the browser to the login page, saying why.
api.interceptors.response.use(
    (response) => response,
    (error) => {
        const status = error?.response?.status;
        const url: string = error?.config?.url ?? '';
        // No answer at all — not a refusal, not an error of the server: it may
        // be away. One probe decides, and one page-wide state says so
        // (components/server-gate.tsx); the session is left alone.
        if (!error?.response && error?.code !== 'ERR_CANCELED' && typeof window !== 'undefined') {
            noteRequestFailed();
        }
        // /login answers 401 for wrong credentials; that is the login form's
        // business, not an expired session.
        const isCredentialsCall = url.includes('/login') || url.includes('/auth/setup');
        const isSessionGone = sessionGone(status, error?.response?.data);

        if (isSessionGone && !isCredentialsCall && typeof window !== 'undefined') {
            const alreadyLeaving = window.location.pathname.startsWith('/auth/login');
            if (!alreadyLeaving) {
                useAuthStore.getState().clearToken();
                const here = window.location.pathname + window.location.search;
                window.location.href =
                    `/auth/login?expired=1&next=${encodeURIComponent(here)}`;
            }
        }
        // A viewer account pressed something that changes the DAQ. Most
        // callers only log a failed request, so say it here, once, rather
        // than leave a button that seems to do nothing.
        if (status === 403 && error?.response?.data?.code === 'read_only') {
            const now = Date.now();
            if (now - lastReadOnlyNotice > 5000) {
                lastReadOnlyNotice = now;
                toast({
                    title: 'This account is read-only',
                    description: 'It can look but not change anything. Ask an administrator for an operator account.',
                    variant: 'destructive',
                });
            }
        }
        return Promise.reject(error);
    },
);

let lastReadOnlyNotice = 0;

/** The server's words when it refused a change because a run is going (409
 *  from set_run_number, set_data_size_limit, set_limit_data_size...), else null. */
export function runGoingRefusal(error: unknown): string | null {
    const res = (error as { response?: { status?: number; data?: { message?: string } } })?.response
    if (res?.status !== 409) return null
    return res.data?.message ?? 'A run is going: this can be changed once it has stopped.'
}

export default api;

/** The address of this server, for a command a person copies. */
export const apiAddress = () => (api.defaults.baseURL || (typeof window !== 'undefined' ? window.location.origin : '')).replace(/\/$/, '');
