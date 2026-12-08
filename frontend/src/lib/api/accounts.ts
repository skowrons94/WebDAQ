// Logging in, accounts and API tokens.
import type { ApiToken, TokenLimits } from '@/lib/api-tokens';
import api from './client';

export const login = (username: string, password: string) =>
    api.post('/login', { username, password });

// An account made by the person themself (Settings → Installation decides
// whether, and whether it waits for an administrator).
export type Registration = { username: string; password: string; full_name?: string; email?: string; note?: string }
export const registerAccount = (value: Registration) =>
    api.post('/auth/register', value).then(res => res.data as ({ status: 'pending'; username: string; message: string } | Session));
export const approveAccount = (id: number, role: string) =>
    api.post(`/users/${id}/approve`, { role }).then(res => res.data.user);


// ── Accounts ─────────────────────────────────────────────────────────────────
// viewer: sees everything, changes nothing. operator: runs the experiment.
// admin: an operator who also manages the accounts.
export type Role = 'viewer' | 'operator' | 'admin';

export interface Account {
    id: number;
    username: string;
    email: string | null;
    role: Role;
    active: boolean;
    created_at: string | null;
    last_login: string | null;
    /** Registered by the person themself, waiting for an administrator. */
    pending?: boolean;
    full_name?: string | null;
    request_note?: string | null;
}

export interface Session {
    token: string;
    username: string;
    role: Role;
    /** Logged in with the account and password every installation used to be created with. */
    default_password?: boolean;
    /** Only from /auth/setup: the installation is new and its setup guide waits for this administrator. */
    setup_guide?: boolean;
}

/** Whether the first administrator still has to be created (a new installation). */
export const getAuthStatus = () =>
    api.get('/auth/status', { timeout: 4000 })
        .then(res => res.data as { setup_required: boolean; setup_code_required: boolean });

/** `setupCode`: asked for when this is not the DAQ computer itself (it is in the server log). */
export const setupFirstAdmin = (username: string, password: string, setupCode?: string) =>
    api.post('/auth/setup', { username, password, setup_code: setupCode }).then(res => res.data as Session);

export const changeOwnPassword = (currentPassword: string, newPassword: string) =>
    api.post('/me/password', { current_password: currentPassword, new_password: newPassword })
        .then(res => res.data as Session);

export const listAccounts = () =>
    api.get('/users').then(res => res.data as { users: Account[]; roles: Role[]; min_password_length: number });

export const createAccount = (username: string, password: string, role: Role) =>
    api.post('/users', { username, password, role }).then(res => res.data.user as Account);

export const updateAccount = (id: number, change: { role?: Role; active?: boolean; password?: string }) =>
    api.patch(`/users/${id}`, change).then(res => res.data.user as Account);

export const deleteAccount = (id: number) =>
    api.delete(`/users/${id}`);

// ── API tokens ───────────────────────────────────────────────────────────────
// What a script sends instead of a password (doc/api.md; lib/api-tokens.ts).
export const listMyTokens = () =>
    api.get('/me/tokens').then(res => res.data as { tokens: ApiToken[] } & TokenLimits);

/** The answer carries the token itself, once: the server keeps only its hash. */
export const createMyToken = (body: Record<string, unknown>) =>
    api.post('/me/tokens', body).then(res => res.data as { token: string; details: ApiToken });

export const revokeMyToken = (id: number) =>
    api.delete(`/me/tokens/${id}`);

/** Everyone's tokens (administrators of the installation). */
export const listAllTokens = () =>
    api.get('/tokens').then(res => res.data as { tokens: ApiToken[] });

export const revokeAnyToken = (id: number) =>
    api.delete(`/tokens/${id}`);

/** The signed-in account's name (often an account the whole shift shares). */
export const getMe = () =>
    api.get('/me').then(res => res.data as Me);

export interface Me {
    id: number;
    username: string;
    /** The role in THIS experiment; null when the account may not open it. */
    role: Role | null;
    /** The account's own role, the same in every experiment. */
    installation_role: Role;
    installation_admin: boolean;
    member: boolean;
    experiment_admin: boolean;
    experiment: { title: string; directory: string };
    /** Not a member: the experiment's administrators, and the sentence that explains. */
    ask?: string[];
    message?: string;
}
