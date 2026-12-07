import { create } from 'zustand';

type AuthState = {
    token: string | null;
    /** localStorage has been read (in the browser, after the first render). */
    hydrated: boolean;
    setToken: (token: string) => void;
    clearToken: () => void;
    /** Read the saved token. Called by AuthGate after hydration. */
    hydrate: () => void;
    /**
     * This session was opened with the account and password every installation
     * used to be created with ("luna"), which anyone can read in the source.
     * Kept until the password is changed, so the reminder survives a reload.
     */
    defaultPassword: boolean;
    setDefaultPassword: (value: boolean) => void;
};

// The token starts as null on the server AND in the browser, so the first
// client render matches the static HTML (reading localStorage here, at module
// load, made every signed-in page render differently from its HTML: React
// errors #418/#423 on each full load). AuthGate reads it once mounted.
const readSaved = (): string | null => {
    try {
        return typeof window !== 'undefined' ? localStorage.getItem('authToken') : null;
    } catch {
        return null;
    }
};

const DEFAULT_PASSWORD_KEY = 'authDefaultPassword';

const readDefaultPassword = (): boolean => {
    try {
        return typeof window !== 'undefined' && localStorage.getItem(DEFAULT_PASSWORD_KEY) === '1';
    } catch {
        return false;
    }
};

const useAuthStore = create<AuthState>((set) => ({
    defaultPassword: false,
    setDefaultPassword: (value: boolean) => {
        try {
            if (value) localStorage.setItem(DEFAULT_PASSWORD_KEY, '1');
            else localStorage.removeItem(DEFAULT_PASSWORD_KEY);
        } catch {
            /* private mode: the reminder just does not survive a reload */
        }
        set({ defaultPassword: value });
    },
    token: null,
    hydrated: false,
    setToken: (token: string) => {
        // Storage may be blocked (private window, policy): the session then
        // lasts as long as the page, and login must not throw.
        if (typeof window !== 'undefined') {
            try { localStorage.setItem('authToken', token); } catch { /* blocked */ }
        }
        set({ token, hydrated: true });
    },
    clearToken: () => {
        if (typeof window !== 'undefined') {
            try {
                localStorage.removeItem('authToken');
                localStorage.removeItem(DEFAULT_PASSWORD_KEY);
            } catch { /* blocked: nothing was stored */ }
        }
        set({ token: null, hydrated: true, defaultPassword: false });
    },
    hydrate: () => set({ token: readSaved(), hydrated: true, defaultPassword: readDefaultPassword() }),
}));

/** The token for a request: the store's, or the saved one before hydration. */
export const currentToken = (): string | null => {
    const { token, hydrated } = useAuthStore.getState();
    return hydrated ? token : readSaved();
};

export default useAuthStore;
