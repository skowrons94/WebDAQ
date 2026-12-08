import axios from 'axios';
import { sessionGone } from '@/lib/request-error'
import { LiveCache, type LiveResult } from '@/lib/live';
import useAuthStore, { currentToken } from '@/store/auth-store';
import { toast } from '@/components/ui/use-toast';
import { noteRequestFailed, noteRestartAsked, setProbeAddress } from '@/store/server-link-store';
import type {
    LogEntry, LogbookSettings, LogbookType, TimelinePage,
} from '@/lib/logbook';
import type { ApiToken, TokenLimits } from '@/lib/api-tokens';
import type { CurrentExperiment, Experiment, ExperimentList } from '@/lib/experiments';
import type {
    Deposit, DepositForm, DepositPrefill, ExportEstimate, ExportFormat, ExportJob, ExportOptions,
    ExportSelection, RepositorySettings, RunDeposit,
} from '@/lib/export';
import {
    seriesRoute, type MetricBackend, type MetricConnection, type Retention, type RetentionLimits,
} from '@/lib/metric-store';

import type {
    BundlePlan, DatabaseCheck, DiagnosticReport, DiagnosticSummary,
} from '@/lib/diagnostics';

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
const spectrum = { pausable: true } as const

// Small view preferences kept by the server for everyone (the waveform and PSD
// channel selections, the trace chosen per board): GET /api/cache, POST to save.
// Through the API client, with the login: a bare fetch was refused (401).
export type ViewCacheType = 'visualization-channels' | 'wave-config'
export const readViewCache = <T = Record<string, unknown>>(type: ViewCacheType): Promise<T | null> =>
    api.get('/api/cache', { params: { type } }).then(res => (res.data?.success ? res.data.data as T : null));
export const writeViewCache = (type: ViewCacheType, data: Record<string, unknown>) =>
    api.post('/api/cache', { type, data }).then(res => res.data);


// Where the pages ask "is the DAQ server there" (store/server-link-store.ts).
setProbeAddress(serverAddress('/api/server-control'));

api.interceptors.request.use((config) => {
    const token = currentToken();
    if (token) {
        config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
});

// A token is good for seven days, so an unusually long session can still expire.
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

/** `overwrite`: the person confirmed replacing a run that already exists. */
export const startRun = (options?: { overwrite?: boolean }) =>
    api.post('/experiment/start_run', options?.overwrite ? { overwrite: true } : undefined);

export const stopRun = () => 
    api.post('/experiment/stop_run');

export const addNote = (runNumber: number, note: string) =>
    api.post('/experiment/add_note', { run_number: runNumber, note });

// ── Run parameters ───────────────────────────────────────────────────────────
// What a run records besides its name and type is the experiment's own list
// (server/app/services/run_fields.py; Settings → Run parameters).

export type RunFieldType = 'number' | 'text' | 'choice';

/** One parameter the experiment records with each run. */
export interface RunField {
    /** What programs call it; never changed once runs carry it. */
    key: string;
    label: string;
    type: RunFieldType;
    unit?: string;
    choices?: string[];
    description?: string;
    /** A URI from a vocabulary, where there is one. */
    term?: string;
    /** Offered again, with the last value, for the next run. */
    carry_over: boolean;
}

/** A recorded value, with the definition it was entered under. */
export interface RunParameter {
    value: number | string;
    label: string;
    type: RunFieldType;
    unit?: string;
    description?: string;
    term?: string;
}

export type RunParameters = Record<string, RunParameter>;

/** A kind of run the experiment tells apart (a long run, a background…). */
export interface RunType {
    /** What a run records. */
    value: string;
    label: string;
    /** Taken with beam on target (a background is not): stated in its logbook entry. */
    beam: boolean;
}

export interface RunSetup { fields: RunField[]; run_types: RunType[] }

export const getRunFields = () =>
    api.get('/experiment/run_fields').then(res => res.data as RunSetup & { types: RunFieldType[] });

/** Replace the run parameters, the run types, or both; what is left out stays. */
export const setRunFields = (change: Partial<RunSetup>) =>
    api.put('/experiment/run_fields', change).then(res => res.data as RunSetup);

// ── The experiment's description ─────────────────────────────────────────────
// Who took the data, under what licence they may be reused, and the identifier
// runs refer to (server/app/services/experiment_info.py; Settings → Experiment
// description).

export interface ExperimentCreator {
    name: string;
    /** ORCID iD, as 0000-0002-1825-0097. */
    orcid?: string;
    affiliation?: string;
    /** ROR id of the affiliation, as 05a28rw58. */
    ror?: string;
}

export interface LicenseOption { id: string; name: string; url: string; summary: string }

export interface ExperimentDescription {
    title: string;
    description: string;
    keywords: string[];
    creators: ExperimentCreator[];
    /** An SPDX identifier from `licenses`, a web address or a sentence; '' while none is chosen. */
    license: string;
    funding: string[];
    /** Of the experiment as a whole, once deposited somewhere that gives one. */
    doi: string;
    facility: string;
}

export interface ExperimentInfo extends ExperimentDescription {
    /** Made once by the server, never changed; null only where conf/ cannot be written. */
    identifier: string | null;
    /** The same as it is written into files: urn:uuid:… */
    identifier_uri: string | null;
    licenses: LicenseOption[];
}

export const getExperimentInfo = () =>
    api.get('/experiment/info').then(res => res.data as ExperimentInfo);

/** Change the fields given; the others, and the identifier, stay. */
export const setExperimentInfo = (change: Partial<ExperimentDescription>) =>
    api.put('/experiment/info', change).then(res => res.data as ExperimentInfo);

/** Record the DOI a repository gave a run; '' takes it away. */
export const setRunDoi = (runNumber: number, doi: string) =>
    api.post('/experiment/add_run_metadata', { run_number: runNumber, doi });

// ── The installation ─────────────────────────────────────────────────────────
// Its name, the modules in use, and the template new experiments start from
// (server/app/services/site.py; Settings → Installation, administrators).

export interface SiteSettings {
    name: string;
    modules: Record<string, boolean>;
    available_modules: { key: string; label: string; description: string }[];
    /** The settings files a new experiment starts with; empty when none were saved. */
    template: string[];
    /** Whether the server asks GitHub once a day for the latest release. */
    update_check: boolean;
    /** The repository whose releases are looked at (owner/name). */
    update_repository: string;
    /** The laboratory or institute, where it names itself. */
    organisation: string;
    /** Whether people may make their own account: off, approval (default), open (viewers at once). */
    registration: 'off' | 'approval' | 'open';
    /** '#rrggbb', or '' for the built-in colour. */
    accent: string;
    /** Where the logo is served, or null when there is none. */
    logo: string | null;
    logo_max_bytes: number;
    /** 'browser', 'UTC' or a zone such as Europe/Rome. */
    time_zone: string;
    date_format: 'browser' | 'iso' | 'dmy' | 'mdy';
}

export const getSiteSettings = () =>
    api.get('/site/settings').then(res => res.data as SiteSettings);

export const setSiteSettings = (change: { name?: string; modules?: Record<string, boolean>;
                                         update_check?: boolean; update_repository?: string;
                                         organisation?: string; accent?: string;
                                         registration?: 'off' | 'approval' | 'open';
                                         time_zone?: string; date_format?: string }) =>
    api.put('/site/settings', change).then(res => res.data as SiteSettings);

/** The installation's logo: the image file itself is the body. */
export const setSiteLogo = (file: File) =>
    api.put('/site/logo', file, { headers: { 'Content-Type': file.type || 'application/octet-stream' } })
       .then(res => res.data as SiteSettings);

export const deleteSiteLogo = () =>
    api.delete('/site/logo').then(res => res.data as SiteSettings);

/** What the server knows about releases (server/app/services/updates.py; administrators). */
export interface UpdateStatus {
    enabled: boolean;
    repository: string;
    /** The version that is running: a git describe, a tag, or 'unknown'. */
    running: string;
    /** When GitHub was last asked (UTC, ISO), or null: not since the server started. */
    checked_at: string | null;
    /** Whether that answer could be used; null before any check. */
    ok: boolean | null;
    message: string | null;
    latest: string | null;
    /** The release notes of `latest`. */
    url: string | null;
    comparison: 'newer' | 'current' | 'unknown' | null;
    /** Which releases count: the latest, or the latest including pre-releases. */
    channel?: 'stable' | 'prerelease';
    /** The one version this installation is kept at, or null. */
    pinned?: string | null;
    /** The release notes of `latest`, as the release page has them (plain text). */
    notes?: string | null;
    /** Installing it from the page (server/app/services/update_install.py). */
    install?: UpdateInstall;
}

/** One change of version, as the supervisor recorded it. */
export interface VersionChange {
    result: 'done' | 'rolled_back' | 'refused' | 'stuck';
    kind: 'update' | 'go_back';
    from: string | null;
    to: string | null;
    at: string | null;
    reason: string | null;
    requested_by: string | null;
}

export interface UpdateJob {
    state: 'idle' | 'working' | 'failed';
    step: 'starting' | 'downloading' | 'checking' | 'unpacking' | 'backing_up' | 'restarting' | null;
    version: string | null;
    done: number;
    total: number | null;
    message: string | null;
}

export interface UpdateInstall {
    /** How this WebDAQ was installed: only 'managed' (an installer) updates itself. */
    kind: 'managed' | 'container' | 'checkout' | 'unpacked';
    can_install: boolean;
    /** Why not, in a sentence. */
    reason: string | null;
    /** Where it cannot: the commands to type instead. */
    how: { text: string; commands: string[] } | null;
    platform: string;
    /** 'signed': releases are checked against this installation's key; 'checksum': against the release's own list only. */
    trust: 'signed' | 'checksum';
    settings: {
        channel: 'stable' | 'prerelease';
        pinned: string | null;
        health_minutes: number;
        schedule: { version: string; at: string; by: string | null } | null;
        schedule_result: { version: string | null; at: string | null; result: 'started' | 'not_installed'; message: string } | null;
    };
    job: UpdateJob;
    target: { version: string; file: string; size: number | null; downloadable: boolean; signed: boolean } | null;
    current: string | null;
    /** The version kept on disk for going back. */
    previous: string | null;
    /** Versions unpacked on this computer and not in use (uploaded, or downloaded and not installed). */
    staged: string[];
    last: VersionChange | null;
    trial: { to: string; from: string } | null;
}

export const getUpdateStatus = () =>
    api.get('/site/updates', { timeout: 8000 }).then(res => res.data as UpdateStatus);

/** Ask GitHub now. */
export const checkForUpdates = () =>
    api.post('/site/updates/check').then(res => res.data as UpdateStatus);

export const setUpdateSettings = (changes: { channel?: 'stable' | 'prerelease'; pinned?: string | null; health_minutes?: number }) =>
    api.put('/site/updates/settings', changes).then(res => res.data as UpdateStatus);

/** Download, check, back up and switch to this version: the server restarts at the end. */
export const installUpdate = (version: string) =>
    api.post('/site/updates/install', { version }).then(res => res.data as UpdateStatus);

/** A release brought as files: the archive for this computer and the SHA256SUMS of its release. */
export const uploadUpdate = (file: File, sums: File, signature?: File | null) => {
    const form = new FormData();
    form.append('file', file);
    form.append('sums', sums);
    if (signature) form.append('signature', signature);
    return api.post('/site/updates/upload', form, { timeout: 0 })
        .then(res => res.data as UpdateStatus & { uploaded: { version: string; trust: 'signed' | 'checksum' } });
};

/** Switch to the version that was in use before the last update. */
export const goBackToPreviousVersion = () =>
    api.post('/site/updates/go-back').then(res => res.data as UpdateStatus);

export const planUpdate = (version: string, at: string) =>
    api.put('/site/updates/schedule', { version, at }).then(res => res.data as UpdateStatus);

export const cancelPlannedUpdate = () =>
    api.delete('/site/updates/schedule').then(res => res.data as UpdateStatus);

/**
 * The version the server says it is, without a session (the footer); null
 * when it does not say. Asked where the pages come from, like the server
 * indicator: that is the DAQ server itself in an installed WebDAQ.
 */
export const getServerVersion = async (): Promise<string | null> => {
    try {
        const res = await fetch('/api/server-control');
        const body = await res.json();
        return typeof body?.version === 'string' && body.version !== 'unknown' ? body.version : null;
    } catch {
        return null;
    }
};

/** Make the running experiment's settings what a new experiment starts with. */
export const saveExperimentTemplate = () =>
    api.post('/site/template').then(res => res.data as { template: string[] });

export const clearExperimentTemplate = () =>
    api.delete('/site/template').then(res => res.data as { template: string[] });

// ── Experiments ──────────────────────────────────────────────────────────────
// The experiments this installation knows, and opening another one
// (server/app/services/experiments.py; Settings → Experiments, administrators).

export const listExperiments = () =>
    api.get('/experiments').then(res => res.data as ExperimentList);

/** Which experiment the server runs: also asked while waiting for it to come back in another. */
export const getCurrentExperiment = () =>
    api.get('/experiments/current', { timeout: 4000 }).then(res => res.data as CurrentExperiment);

export const createExperiment = (name: string) =>
    api.post('/experiments', { name }).then(res => res.data.experiment as Experiment);

export const addExistingExperiment = (directory: string) =>
    api.post('/experiments/existing', { directory }).then(res => res.data.experiment as Experiment);

/** Folders in the base folder that hold an experiment and are not on the list. */
export type FoundExperiment = { directory: string; name: string; title: string; runs: number; first_run: string | null; last_run: string | null }
// Warnings each person has hidden for a while (server/app/services/snoozes.py):
// key → until (Unix seconds).
export const getSnoozes = () =>
    api.get('/me/snoozes').then(res => res.data as { hidden: Record<string, number>; choices_min: number[] });
export const setSnooze = (key: string, minutes: number) =>
    api.put(`/me/snoozes/${encodeURIComponent(key)}`, { minutes }).then(res => res.data.hidden as Record<string, number>);
export const clearSnooze = (key: string) =>
    api.delete(`/me/snoozes/${encodeURIComponent(key)}`).then(res => res.data.hidden as Record<string, number>);

export const discoverExperiments = () =>
    api.get('/experiments/discover').then(res => res.data as { base: string; found: FoundExperiment[]; partial: boolean; readable: boolean });

export const setExperimentsBase = (directory: string) =>
    api.put('/experiments/base', { directory }).then(res => res.data.base as string);

export const setExperimentArchived = (id: string, archived: boolean) =>
    api.patch(`/experiments/${id}`, { archived }).then(res => res.data.experiment as Experiment);

/** The server answers, then stops and starts again in that experiment. */
export const openExperiment = (id: string) =>
    api.post(`/experiments/${id}/open`).then(res => {
        // The server restarts in the other experiment: the pages say
        // "restarting", not "not answering", while it is between the two.
        noteRestartAsked();
        return res.data as { restarting: boolean; experiment: Experiment };
    });

// ── Backups ──────────────────────────────────────────────────────────────────
// Archives of the experiment's records — the run database, conf/, calib/ and
// the small files of each run, never raw data (server/app/services/backup.py;
// Settings → Backups, administrators).

export interface BackupInfo {
    name: string;
    kind: 'auto' | 'manual';
    /** ISO time, UTC. */
    created: string;
    size: number;
    /** false: the file is there but cannot be read as a backup. */
    readable: boolean;
    includes_credentials: boolean | null;
    /** The built-in store of rates and trends (metrics.db) is in it. */
    includes_trends?: boolean | null;
    webdaq_version: string | null;
    included: { database: boolean; conf: number; calib: number; runs: number; run_files: number } | null;
    /** Logbook attachments kept next to the archive (backups/attachments/), not in it: an automatic one. */
    attachments_outside?: number;
}

export interface BackupList {
    backups: BackupInfo[];
    /** Where the archives are, on the DAQ computer. */
    directory: string;
    experiment: string;
    keep_automatic: number;
    record_max_bytes: number;
    /** Whether an archive is made every day (conf/backup.json). */
    automatic: boolean;
    /** How large the trends (metrics.db) are now; null when there are none. */
    trends_bytes?: number | null;
}

/** Switch the daily archive of this experiment on or off. */
export const setAutomaticBackups = (automatic: boolean) =>
    api.put('/backups/settings', { automatic }).then(res => res.data as { automatic: boolean });

// ── Demo mode ────────────────────────────────────────────────────────────────
// Trying the program without hardware: a simulated board and beam current,
// per experiment (server/app/services/demo.py; Settings → Demo mode).

export interface DemoState {
    enabled: boolean;
    /** The developers' TEST_FLAG: every board is simulated and nothing here switches it. */
    test_mode: boolean;
    simulated_boards: number;
    real_boards: number;
    /** Why a run cannot start with these boards in this mode, when it cannot. */
    problem: string | null;
}

export const getDemo = () =>
    api.get('/experiment/demo', { timeout: 6000 }).then(res => res.data as DemoState);

export const setDemo = (enabled: boolean) =>
    api.put('/experiment/demo', { enabled }).then(res => res.data as DemoState);

// ── The setup guide ──────────────────────────────────────────────────────────
// How far the guide of a new installation got (server/app/services/
// setup_guide.py; administrators). Its steps save through the routes above.

export type GuideStatus = 'never' | 'pending' | 'done' | 'dismissed';
export type GuideOutcome = 'done' | 'skipped';

export interface RunFieldSet { key: string; label: string; description: string; fields: RunField[] }

export interface SetupGuide {
    status: GuideStatus;
    /** Index into `order`. */
    step: number;
    steps: Record<string, GuideOutcome>;
    order: string[];
    run_field_sets: RunFieldSet[];
    started_by?: string;
    updated_by?: string;
    updated_at?: string;
}

export const getSetupGuide = () =>
    api.get('/setup/guide').then(res => res.data as SetupGuide);

export const setSetupGuide = (change: { status?: Exclude<GuideStatus, 'never'>; restart?: boolean; step?: number;
                                        steps?: Record<string, GuideOutcome | null> }) =>
    api.put('/setup/guide', change).then(res => res.data as SetupGuide);

export interface StorageInfo {
    directory: string;
    data_directory: string;
    free_bytes: number | null;
    total_bytes: number | null;
    backups_directory: string;
    automatic_backups: boolean;
    keep_automatic: number;
}

export const getSetupStorage = () =>
    api.get('/setup/storage').then(res => res.data as StorageInfo);

export const getBackups = () =>
    api.get('/backups').then(res => res.data as BackupList);

export const createBackup = (withCredentials = true, withTrends = false) =>
    api.post('/backups', { with_credentials: withCredentials, with_trends: withTrends })
        .then(res => res.data as { backup: BackupInfo });

export const downloadBackup = (name: string) =>
    api.get(`/backups/${encodeURIComponent(name)}`, { responseType: 'blob' }).then(res => res.data as Blob);

export const deleteBackup = (name: string) =>
    api.delete(`/backups/${encodeURIComponent(name)}`).then(res => res.data as { backups: BackupInfo[] });

/** Label a run. `parameters`: {key: value as typed}; '' clears one. */
export const addRunMetadata = (runNumber: number, targetName: string, runType: string,
                               parameters: Record<string, string | number | null> = {}) =>
    api.post('/experiment/add_run_metadata', {
        run_number: runNumber,
        target_name: targetName,
        run_type: runType,
        parameters,
    });

export const getRunMetadata = (runNumber: number) =>
    api.get(`/experiment/get_run_metadata/${runNumber}`);

/** A run's record, or null (200, not a 404) when that number has none. */
export const getRunMetadataIfAny = (runNumber: number) =>
    api.get(`/experiment/get_run_metadata/${runNumber}`, { params: { missing_ok: 1 } });

export const getRunMetadataAll = () =>
    api.get('/experiment/get_run_metadata');

export const updateRunFlag = (runNumber: number, flag: string) =>
    api.post('/experiment/update_run_flag', { run_number: runNumber, flag });

export const appendRunNoteApi = (runNumber: number, text: string, author: string) =>
    api.post('/experiment/append_run_note', { run_number: runNumber, text, author }).then(res => res.data);

/** Save edited notes. `baseNotes` is the text the editor started from: notes
 *  added meanwhile are kept (appended below), or the save is refused with 409
 *  when the text was changed some other way. Resolves to the notes saved. */
export const updateRunNotes = (runNumber: number, notes: string, baseNotes?: string) =>
    api.post('/experiment/update_run_notes', { run_number: runNumber, notes, base_notes: baseNotes })
        .then(res => res.data as { notes: string; merged: boolean });

// Functions for board management
export const getBoardConfiguration = () =>
    api.get('/experiment/get_board_configuration');

export const addBoard = (boardData: any) =>
    api.post('/experiment/add_board', boardData);

export const removeBoard = (boardId: string) =>
    api.post('/experiment/remove_board', { id: boardId });

/** The boards rebuilt from their register files after a damaged settings file were checked. */
export const confirmBoards = () =>
    api.post('/experiment/confirm_boards').then(res => res.data as { confirmed: number });

// ── Digitizer drivers ────────────────────────────────────────────────────────
// Every board belongs to a driver (server/app/boards/drivers): the built-in
// ones (CAEN, SIS3316, the simulated board of demo mode) or one a laboratory
// added as a plug-in file. A driver without pages of its own is "generic":
// its forms are drawn from the schemas it declares. See lib/daq-drivers.ts.
/** A setting as a driver declares it; `group` is the heading it is drawn under. */
export type DaqField = CurrentModuleField & { group?: string };
export type DaqValues = Record<string, number | string | boolean>;
export interface DaqCapabilities {
    energy_spectra: boolean;
    psd: boolean;
    time_between_hits: boolean;
    waveforms: boolean;
    /** Recording waveforms can be switched on and off for a board. */
    waveform_switch: boolean;
    list_mode_files: boolean;
    rates: boolean;
    timestamps: boolean;
    /** Settings may be changed while a run is going. */
    online_settings: boolean;
    scan: boolean;
    free_running: boolean;
    synchronisation: boolean;
    simulated: boolean;
    variants: string[];
}
export interface DaqDataFormat {
    name: string;
    pattern: string;
    media_type: string;
    description: string;
    documentation: string;
    reader: string;
}
export interface DaqDriver {
    key: string;
    label: string;
    description: string;
    version: string;
    builtin: boolean;
    /** "built in", or the plug-in file it came from. */
    source: string;
    /** False for a plug-in that could not be loaded; `error` says why. */
    available: boolean;
    error: string | null;
    /** May be chosen in "add a board" in the experiment's present mode. */
    offered: boolean;
    // The rest only for a driver that is available.
    capabilities?: DaqCapabilities;
    connection_schema?: DaqField[];
    board_schema?: DaqField[];
    channel_schema?: DaqField[];
    data_formats?: DaqDataFormat[];
    /** Hand-written pages: 'caen-registers', 'tuner', 'sis3316'. */
    pages?: string[];
    /** No hand-written pages: everything is drawn from the schemas. */
    generic?: boolean;
    max_board_id?: number;
    demo_only?: boolean;
}
export interface DaqDriverList {
    drivers: DaqDriver[];
    plugins_dir: string;
    demo: boolean;
}
/** A configured board with what its driver offers, as /daq/boards lists it. */
export interface DaqBoard {
    id: string | number;
    name?: string;
    chan?: number | string;
    dpp?: string;
    link_type?: string;
    link_num?: string | number;
    vme?: string;
    vendor?: string;
    simulated?: boolean;
    connection?: DaqValues;
    serial?: string | number | null;
    firmware?: string | null;
    driver: string;
    driver_label: string;
    driver_version: string;
    driver_available: boolean;
    driver_error: string | null;
    pages: string[];
    generic: boolean;
    capabilities: DaqCapabilities | null;
}
export interface DaqBoardList {
    boards: DaqBoard[];
    /** Said on the run page when boards of different drivers share no clock. */
    mixed_drivers_notice: string | null;
    /** Why a run would be refused as far as the drivers go. */
    problem: string | null;
}
export interface DaqScanResult {
    label: string;
    connection: DaqValues;
    model?: string | null;
    serial?: string | number | null;
    channels?: number | null;
}
export interface DaqProbeResult {
    model?: string | null;
    serial?: string | number | null;
    firmware?: string | null;
    channels?: number | null;
}
export interface DaqBoardSettings {
    board: DaqBoard;
    board_schema: DaqField[];
    channel_schema: DaqField[];
    settings: { board: DaqValues; channels: DaqValues[] };
    running: boolean;
    /** The driver takes new settings during a run. */
    online: boolean;
    data_formats: DaqDataFormat[];
}
export interface DaqSettingsChange {
    board?: DaqValues;
    /** By channel number. */
    channels?: Record<string, DaqValues>;
}
export const getDaqDrivers = () =>
    api.get('/daq/drivers').then(res => res.data as DaqDriverList);
export const scanDaqDriver = (key: string) =>
    api.post(`/daq/drivers/${encodeURIComponent(key)}/scan`).then(res => res.data as { found: DaqScanResult[] });
export const probeDaqDriver = (key: string, connection: DaqValues) =>
    api.post(`/daq/drivers/${encodeURIComponent(key)}/probe`, { connection }).then(res => res.data as DaqProbeResult);
export const getDaqBoards = () =>
    api.get('/daq/boards').then(res => res.data as DaqBoardList);
/** The board list with each board's driver, in the shape getBoardConfiguration
 *  answers ({ data }), so a page changes one name. The plain list when the
 *  driver routes cannot be read; lib/daq-drivers.ts then reads the old fields. */
export const getBoardsWithDrivers = (): Promise<{ data: DaqBoard[] }> =>
    getDaqBoards().then(res => ({ data: res.boards })).catch(() => getBoardConfiguration());
export const getDaqBoardSettings = (boardId: string | number) =>
    api.get(`/daq/boards/${encodeURIComponent(String(boardId))}/settings`).then(res => res.data as DaqBoardSettings);
export const updateDaqBoardSettings = (boardId: string | number, change: DaqSettingsChange) =>
    api.put(`/daq/boards/${encodeURIComponent(String(boardId))}/settings`, change)
        .then(res => res.data as DaqBoardSettings & { applied: boolean; message: string });

// Plug-in files of the installation (its administrators only): the Python
// files that add a digitizer driver ('daq'), a current module ('current') or a
// slow-control driver ('slow_control').
export type PluginKind = 'daq' | 'current' | 'slow_control';
export interface PluginFile {
    name: string;
    size: number;
    /** Unix seconds. */
    modified: number;
    /** False for a file installed since the server last looked. */
    loaded: boolean;
    provides: { key: string; label: string }[];
    errors: string[];
}
export interface PluginKindListing {
    what: string;
    directory: string;
    files: PluginFile[];
}
export interface PluginListing {
    warning: string;
    kinds: Record<PluginKind, PluginKindListing>;
}
export interface PluginInstalled {
    name: string;
    replaced: boolean;
    restart_needed: boolean;
    provides: { key: string; label: string }[];
    errors: string[];
}
export const getPlugins = () =>
    api.get('/site/plugins').then(res => res.data as PluginListing);
export const installPlugin = (kind: PluginKind, file: File, replace = false) => {
    const form = new FormData();
    form.append('file', file);
    if (replace) form.append('replace', '1');
    return api.post(`/site/plugins/${kind}`, form)
        .then(res => res.data as PluginListing & { installed: PluginInstalled });
};
export const removePlugin = (kind: PluginKind, name: string) =>
    api.delete(`/site/plugins/${kind}/${encodeURIComponent(name)}`).then(res => res.data as PluginListing);

// ── Struck SIS3316 (Ethernet) ────────────────────────────────────────────────
// A board dict with vendor 'sis3316' carries its IP address in link_num. Its
// settings are sis3316daq's model (board / channel_defaults / sparse channels),
// not CAEN registers; see server/native/sis3316daq/sis3316daq/settings.py.
export type Sis3316ChannelSettings = {
    enabled: boolean;
    invert: boolean;
    input_range: string;
    termination_50ohm: boolean;
    dac_offset: number;
    internal_trigger: boolean;
    external_trigger: boolean;
    trigger_peaking: number;
    trigger_gap: number;
    trigger_threshold: number;
    high_energy_threshold: number;
    cfd: 'off' | 'zero' | '50';
    trigger_pulse_length: number;
    energy_peaking: number;
    energy_gap: number;
    tau_table: number;
    tau_factor: number;
    energy_extra_filter: number;
    energy_pickup_index: number;
    histogram_divider: number;
    histogram_offset: number;
    histogram_pileup: boolean;
};

export type Sis3316BoardSettings = {
    sample_clock_mhz: number;
    header_id: number;
    readout_interval_ms: number;
    bank_threshold_words: number;
    trigger_gate_window: number;
    pre_trigger_delay: number;
    raw_samples: number;
    raw_start_index: number;
    pileup_window: number;
    repileup_window: number;
    save_peak_accumulators: boolean;
    save_maw_values: boolean;
    maw_test_buffer_length: number;
    maw_test_buffer_pretrigger: number;
    maw_test_buffer_energy: boolean;
    onboard_histograms: boolean;
    nim_ti_as_trigger: boolean;
    nim_ti_timestamp_clear: boolean;
    lemo_co_select: number;
    lemo_to_select: number;
    lemo_uo_select: number;
    spectrum_bins: number;
    [key: string]: number | boolean | string;
};

export type Sis3316Settings = {
    board: Sis3316BoardSettings;
    channel_defaults: Sis3316ChannelSettings;
    channels: Record<string, Partial<Sis3316ChannelSettings>>;
};

export type Sis3316SettingsResponse = {
    settings: Sis3316Settings;
    defaults: Sis3316Settings;
    clock_choices: number[];
    input_ranges: string[];
    running: boolean;
};

export type Sis3316Info = {
    model: string;
    serial: number;
    mac: string;
    vme_fpga_firmware: string;
    adc_fpga_firmware: string[];
    adc_type: string;
    udp_protocol: string;
    hardware_version: number;
    temperature_c: number;
    sample_clock_mhz?: number;
    host?: string;
    failed?: boolean;
    already_configured?: boolean;
};

export const probeSis3316 = (host: string) =>
    api.post('/sis3316/probe', { host }).then(res => res.data as Sis3316Info);
export const getSis3316Info = (boardId: string) =>
    api.get(`/sis3316/${boardId}/info`).then(res => res.data as Sis3316Info);
export const getSis3316Settings = (boardId: string) =>
    api.get(`/sis3316/${boardId}/settings`).then(res => res.data as Sis3316SettingsResponse);
export const setSis3316Settings = (boardId: string, settings: Sis3316Settings) =>
    api.post(`/sis3316/${boardId}/settings`, { settings })
        .then(res => res.data as { settings: Sis3316Settings; applied: boolean; online?: boolean; warning?: string });
// ROOT JSON of the board's own 64K-bin energy histogram (first `bins` bins)
export const getSis3316OnboardHistogram = (boardId: string, channel: number, bins: number) =>
    api.get(`/sis3316/${boardId}/onboard_histogram/${channel}`, { params: { bins } }).then(res => res.data);
export const clearSis3316OnboardHistograms = (boardId: string, channels?: number[]) =>
    api.post(`/sis3316/${boardId}/onboard_histogram/clear`, { channels });
export const getSis3316Counters = (boardId: string) =>
    api.get(`/sis3316/${boardId}/counters`)
        .then(res => res.data as { names: string[]; channels: Record<string, number>[] });
// ROOT JSON of the last trapezoid (MAW test buffer) trace of a channel
export const getSis3316Maw = (boardId: string, channel: number) =>
    api.get(`/sis3316/${boardId}/maw/${channel}`).then(res => res.data);

// ── Multi-board synchronisation ──────────────────────────────────────────────
// There is no separate sync setting: whether a board joins the chain is decided
// by its own Acquisition Control register (0x8100), edited in the CAEN
// dashboard. This endpoint reads those registers back and reports the resulting
// chain. To CHANGE it, write reg_8100 with setSetting().

/** Acquisition Control (0x8100) bits[1:0] — Start/Stop Mode Selection. */
export const START_MODE_SW = 0
export const START_MODE_SIN_GPI = 1
export const START_MODE_FIRST_TRIGGER = 2
export const START_MODE_LVDS = 3

export interface SyncChainEntry {
    board_id: string | number
    name: string
    /** 0x8100[1:0] as configured. */
    start_mode: number
    start_mode_name: string
    /** True when the board waits for an external start (i.e. is in the chain). */
    synchronised: boolean
    /** 0x8100[6]: 0 = internal 50 MHz oscillator, 1 = external CLK-IN. */
    clock_source: number
    /** The whole 0x8100 register, so edits are read-modify-write. */
    acquisition_control: number
    /** 0x811C[17:16]: 0 = Trigger (per 0x8110), 3 = S-IN propagation, ... */
    trg_out_mode: number
    front_panel_io_control: number
    /** 0x8110[31]: software trigger reaches TRG-OUT (the master needs this). */
    sw_trigger_to_trg_out: number
    /** 0x8110[30]: TRG-IN reaches TRG-OUT (needed to forward down the chain). */
    ext_trigger_to_trg_out: number
    trg_out_mask: number
    role: 'master' | 'slave' | 'independent'
    /** Reasons this board's start signal would not propagate; empty when fine. */
    problems: string[]
    /** Position in the chain, master first. Absent for an independent board. */
    chain_position?: number
    /**
     * What this board actually needs for the chain to start — the master makes
     * its own trigger, so it needs no TRG-IN → TRG-OUT, and the last board drives
     * nothing at all.
     */
    needs?: {
        start_mode_first_trigger: boolean
        trg_out_trigger: boolean
        sw_trigger_to_trg_out: boolean
        ext_trigger_to_trg_out: boolean
    }
}

export interface SyncSettings {
    mode: 'daisy-chain' | 'independent'
    chain: SyncChainEntry[]
    synchronised_count: number
    /** False when there is only one board — nothing to chain. */
    applicable: boolean
    /** The register the dashboard edits to change any of this. */
    register: string
    /** The board that fires the software trigger, when there is a chain. */
    master_board_id?: string | number | null
    /**
     * Whether the master was read from the hardware ('board register id') or
     * assumed from the configuration ('configured id') — the latter is a guess,
     * and the two differ when a board's register id is not its link number.
     */
    master_from?: 'board register id' | 'configured id' | 'none'
    /** Boards of different drivers share no clock. */
    mixed_drivers_notice?: string | null
}

export const getSyncSettings = (): Promise<SyncSettings> =>
    api.get('/experiment/get_sync_settings').then(res => res.data);

// ── Board identity / provenance ──────────────────────────────────────────────

export interface CaenBoardInfo {
    board_id: string
    board_index: number
    model_name: string
    model: number
    family_code: number
    form_factor: number
    channels: number
    adc_bits: number
    serial_number: number
    pcb_revision: number
    board_reg_id: number
    dpp_type: string
    dpp_code: number
    ns_per_sample: number
    ns_per_timetag: number
    roc_firmware: string
    amc_firmware: string
    license: string
    channel_enable_mask: number
    acquisition_control: number
    board_configuration: number
    front_panel_io_control: number
    global_trigger_mask: number
    trg_out_enable_mask: number
    run_delay: number
    /** Acquisition Control (0x8100) bits[1:0], as read back from the board. */
    start_mode: number
    start_mode_name: string
    sync_role: 'master' | 'slave' | 'independent'
    conn_type: number
    link_num: number
    node: number
    vme_base: number
    configured_name?: string
    configured_dpp?: string
    link_type?: string
}

export interface SoftwareVersions {
    webdaq: string
    python: string
    platform: string
    caendaq: string | null
    caendaq_has_caen: boolean | null
    acquisition_mode: string
    /** The digitizer drivers of this installation, by key. */
    drivers?: Record<string, { label?: string; version?: string }>
}

export interface BoardInfoResponse {
    /** Each entry also names its driver (driver, driver_label, driver_version). */
    boards: CaenBoardInfo[]
    software: SoftwareVersions
    sync_mode: string
    running: boolean
    mixed_drivers_notice?: string | null
}

/** Live board identity + acquisition registers. `boards` is only populated
 *  while a run is configured (that is when the digitizers are open). */
export const getBoardInfo = (): Promise<BoardInfoResponse> =>
    api.get('/experiment/board_info').then(res => res.data);

// ── Logbook run details ──────────────────────────────────────────────────────
// Read-side access to what a finished run left behind — its record, the beam
// current it was taken with, the boards' configuration, and the ROOT conversion.

export interface RunSummary {
    run_number: number
    start_time: string | null
    end_time: string | null
    duration_s: number | null
    run_type: string | null
    target_name: string | null
    terminal_voltage: number | null
    /** The experiment's run parameters as this run recorded them. */
    parameters?: RunParameters
    accumulated_charge: number | null
    flag: string
    notes: string | null
    sync_mode: string | null
    has_data: boolean
    has_current: boolean
    converted: boolean
    n_data_files: number
    total_bytes: number
    /** False while a run is still in progress (no end time yet). */
    complete: boolean
}

export interface RunFileEntry { name: string; bytes: number }

export interface RunFiles {
    data: RunFileEntry[]
    board_config: RunFileEntry[]
    root: RunFileEntry[]
    current: RunFileEntry | null
    metadata: RunFileEntry | null
    /** roi_history.csv: the ROI counts against charge and time (absent in older servers). */
    roi_history?: RunFileEntry | null
    total_bytes: number
}

export interface BoardConfigDump {
    file: string
    board: Record<string, string>
    n_registers: number
    registers: Record<string, {
        name: string; channel: number; address: string; value: string
    }>
}

export interface RunDetail extends RunSummary {
    /** What the run is called outside this directory: urn:uuid:… */
    identifier?: string | null
    /** Given by the repository the run was deposited in, if it was. */
    doi?: string | null
    /** The sentence to cite the run by. */
    citation?: string | null
    /** The deposits the run is in, newest first. */
    deposits?: RunDeposit[]
    probe_voltage: number | null
    user_id: number | null
    username?: string | null
    stopped_by?: string | null
    board_info: CaenBoardInfo[]
    software_versions: Partial<SoftwareVersions>
    files: RunFiles
    directory: string
    board_configs: BoardConfigDump[]
}

export interface ChargeChannel {
    name: string
    charge_uC: number
    charge_nC: number
    charge_mC: number
    mean_current_uA: number
}

/** One column of a run's stats.csv, as the operator named it on the Stats page. */
export interface RunStatsMetric {
    name: string
    /** Empty when the metric was recorded without one. */
    unit: string
    /** The Graphite path it was read from. */
    source: string
}

export interface RunStatsData {
    available: boolean
    start_time: string | null
    /** ["Time [s]", <metric>, ...] */
    columns: string[]
    /** Per metric column, in the same order; empty if the header was unusable. */
    metrics: RunStatsMetric[]
    /** [elapsed_s, v0, v1, ...] per row, downsampled for plotting. */
    samples: number[][]
    n_samples: number
    downsampled: boolean
}

export interface CurrentData {
    available: boolean
    /** The charge source's monitor label when the run started (current.txt). */
    label?: string
    start_time: string | null
    columns: string[]
    /** [time, ch0, ch1, ...] per row, downsampled for plotting. */
    samples: number[][]
    n_samples: number
    downsampled: boolean
    integration: {
        channels: ChargeChannel[]
        duration_s: number
        method?: string
        note?: string
        /** "run": from the run's start to its stop; "readings": first to last reading. */
        span?: string
        /** Time with no reading within 10 s: left out of the charge. */
        uncovered_s?: number
    } | null
    /** The other current monitors' logs of the run (current_<label>.txt). */
    monitors?: (Omit<CurrentData, 'monitors'> & { label: string; file: string })[]
}

export interface ConversionStatus {
    state: 'idle' | 'running' | 'done' | 'failed'
    outputs: string[]
    converted: boolean
    /** run<N>_coinc.root, from a run that saved both files. */
    coincidences_converted?: boolean
    binary: string | null
    capabilities: {
        ts_unit: boolean
        compression: boolean
        ignore_fail: boolean
        header_boards: boolean
        algo: boolean
        buffer: boolean
        wave: boolean
        force_dual_trace: boolean
        ignore_psd_boards: boolean
        verbose: boolean
        /** Reads .wdqc coincidence files. */
        wdqc?: boolean
    }
    returncode?: number | null
    log?: string[]
    message?: string
    started_at?: number
    finished_at?: number
}

export const getRuns = (): Promise<{ runs: RunSummary[]; rureader_available: boolean }> =>
    api.get('/data/runs').then(res => res.data);

export const getRunDetail = (runNumber: number): Promise<RunDetail> =>
    api.get(`/data/runs/${runNumber}`).then(res => res.data);

export const getRunCurrent = (runNumber: number, maxPoints = 2000): Promise<CurrentData> =>
    api.get(`/data/runs/${runNumber}/current`, { params: { max_points: maxPoints } })
        .then(res => res.data);

export const getRunStats = (runNumber: number, maxPoints = 2000): Promise<RunStatsData> =>
    api.get(`/data/runs/${runNumber}/stats`, { params: { max_points: maxPoints } })
        .then(res => res.data);

export const getConversionStatus = (runNumber: number): Promise<ConversionStatus> =>
    api.get(`/data/runs/${runNumber}/convert`).then(res => res.data);

// Mirrors the RUReader command line; the server drops anything the installed
// binary does not advertise, and says so in the conversion log.
export interface ConversionOptions {
    /** 'coincidences': the .wdqc of a run that saved both files. */
    source?: 'coincidences'
    ts_unit?: string                        // -t: ps | ns | us | ms | s | raw
    algo?: string                           // -a: zlib | lzma | lz4 | zstd
    compression?: number                    // -c: 0-9
    buffer_mb?: number                      // -b: 1-1024
    wave_select?: Record<string, number>    // -w: board id -> wave 1 or 2
    force_dual_trace?: boolean              // --force-dual-trace
    ignore_psd_boards?: boolean             // --ignore-psd-boards
    verbose?: boolean                       // -v
}

export const startConversion = (runNumber: number, options: ConversionOptions = {}) =>
    api.post(`/data/runs/${runNumber}/convert`, options).then(res => res.data);

// Acquisition status / control

export const getSaveData = () => 
    live.get('/experiment/get_save_data').then(r => r.data as any);
export const setSaveData = (value: boolean) => 
    api.post('/experiment/set_save_data', { value: value });

export const getLimitDataSize = () => 
    api.get('/experiment/get_limit_data_size').then(res => res.data);
export const setLimitDataSize = (value: boolean) => 
    api.post('/experiment/set_limit_data_size', { value: value });

export const getDataSizeLimit = () => 
    api.get('/experiment/get_data_size_limit').then(res => res.data);
export const setDataSizeLimit = (value: number) => 
    api.post('/experiment/set_data_size_limit', { value: value });

// DAQ State
export const getCurrentRunNumber = () => 
    live.get('/experiment/get_run_number').then(r => r.data as any);

/** The server's words when it refused a change because a run is going (409
 *  from set_run_number, set_data_size_limit, set_limit_data_size...), else null. */
export function runGoingRefusal(error: unknown): string | null {
    const res = (error as { response?: { status?: number; data?: { message?: string } } })?.response
    if (res?.status !== 409) return null
    return res.data?.message ?? 'A run is going: this can be changed once it has stopped.'
}

export const setRunNumber = (value: number) =>
    api.post('/experiment/set_run_number', { value: value });

export const checkRunDirectoryExists = ( ) => 
    api.get(`/experiment/check_run_directory`).then(res => res.data);

export const getRunStatus = () =>
    live.get('/experiment/get_run_status').then(r => r.data as any);

export const getStartTime = () => 
    live.get('/experiment/get_start_time').then(r => r.data as any);


export const getRebinFactor = () =>
    api.get(`/histograms/rebin`).then(res => res.data);
export const setRebinFactor = (factor: number) =>
    api.post(`/histograms/rebin`, { factor }).then(res => res.data);

// Get the histograms for a given board_id and channel
// params: { pileup: 0 } / { saturated: 0 } leave those events out (src/lib/event-classes.ts).
export const getHistogram = (boardId: string, channel: string, params: Record<string, number> = {}) =>
    live.get(`/histograms/${boardId}/${channel}`, params, spectrum).then(r => r.data as any);
// The same, saying whether it changed since this browser last had it; params
// may add width (plot pixels) and lo/hi (the visible range) for a thinned spectrum.
export const getHistogramLive = (boardId: string, channel: string, params: Record<string, number> = {}): Promise<LiveResult<any>> =>
    live.get(`/histograms/${boardId}/${channel}`, params, spectrum);
// kind: the latest trace of 'any' event, or only of a 'good' (no pile-up, not
// saturated), 'pileup' or 'saturated' one.
export type WaveformKind = 'any' | 'good' | 'pileup' | 'saturated';
export const getWaveform1 = (boardId: string, channel: string, kind: WaveformKind = 'any') =>
    live.get(`/waveforms/1/${boardId}/${channel}`, kind === 'any' ? {} : { kind }, spectrum).then(r => r.data as any);
export const getWaveform2 = (boardId: string, channel: string, kind: WaveformKind = 'any') =>
    live.get(`/waveforms/2/${boardId}/${channel}`, kind === 'any' ? {} : { kind }, spectrum).then(r => r.data as any);
export const getProbe1 = (boardId: string, channel: string) =>
    live.get(`/waveforms/probe1/${boardId}/${channel}`, {}, spectrum).then(r => r.data as any);
export const getProbe2 = (boardId: string, channel: string) =>
    live.get(`/waveforms/probe2/${boardId}/${channel}`, {}, spectrum).then(r => r.data as any);
// Get the histograms for a given board_id and channel
export const getQlong = (boardId: string, channel: string) =>
    live.get(`/qlong/${boardId}/${channel}`, {}, spectrum).then(r => r.data as any);
// Get the histograms for a given board_id and channel
export const getQshort = (boardId: string, channel: string) =>
    live.get(`/qshort/${boardId}/${channel}`, {}, spectrum).then(r => r.data as any);
// Get the histograms for a given board_id and channel
export const getPsd = (boardId: string, channel: string) =>
    live.get(`/psd/${boardId}/${channel}`, {}, spectrum).then(r => r.data as any);
// Waveform control
export const activateWaveform = () =>
    api.post('/waveforms/activate').then(res => res.data);
export const deactivateWaveform = () =>
    api.post('/waveforms/deactivate').then(res => res.data);
export const getWaveformStatus = () =>
    api.get('/waveforms/status').then(res => res.data);
// Per-board waveform control
export const activateWaveformBoard = (boardId: string) =>
    api.post(`/waveforms/activate/${boardId}`).then(res => res.data);
export const deactivateWaveformBoard = (boardId: string) =>
    api.post(`/waveforms/deactivate/${boardId}`).then(res => res.data);
export const getWaveformStatusPerBoard = (): Promise<{ [boardId: string]: boolean }> =>
    live.get('/waveforms/status_per_board').then(r => r.data as any);
// Get ROI histograms
export const getRoiHistogram = (boardId: string, channel: string, roiMin: number, roiMax: number) =>
    api.get(`/histograms/${boardId}/${channel}/${roiMin}/${roiMax}`).then(res => res.data);
// Acquisition file write bandwidth (MB/s), from caendaq statistics
export const getFileBandwidth = () =>
    live.get('/experiment/file_bandwidth').then(r => r.data as any);

// Live per-board / per-channel run statistics (rates) from caendaq
// Polled by several parts of a page at once: one answer serves them for a second.
export const getExperimentStats = () =>
    live.get('/experiment/stats', {}, { maxAgeMs: 1000 }).then(r => r.data as any);

// Reset the acquisition
/** `force`: the Force reset after a failed Stop, the only reset allowed during a run. */
export const reset = (force = false) =>
    api.post('/experiment/reset', force ? { force: true } : {}).then(res => res.data);
// Calibration
export const getCalib = (boardName: string, boardId: string, channel: string) =>
    api.get(`/calib/get/${boardName}/${boardId}/${channel}`);

// Current reading APIs
export const startAcquisitionCurrent = (runNumber: string) =>
    api.post(`/current/start/${runNumber}`);
export const stopAcquisitionCurrent = () =>
    api.post('/current/stop');
export const setSettingCurrent = (setting: string, value: string) =>
    api.post(`/current/set/${encodeURIComponent(setting)}`, { value });
export const getSettingCurrent = (setting: string) =>
    api.get(`/current/get/${setting}`);
export const resetDeviceCurrent = () =>
    api.post('/current/reset');
export const getDataCurrent = () =>
    live.get('/current/data').then(r => r.data as any);
export const getArrayDataCurrent = () =>
    api.get('/current/data_array').then(res => res.data);
export interface LiveCurrentHistory {
    /**
     * Raw: [Unix timestamp in seconds, current in µA].
     * Binned (`bins` requested): [time, mean, min, max], all in µA.
     */
    samples: number[][]
    sampled_at: number
    sample_interval_s: number | null
    channel: number
    binned?: boolean
    /** Seconds covered by one bin — how often the plot can meaningfully change. */
    bin_width_s?: number | null
    source: "controller-buffer" | "graphite" | "run-log" | "none"
}
export const getCurrentHistory = (params: {
    seconds?: number
    since?: number
    maxPoints?: number
    /**
     * Reduce the window to this many points server-side. A run's length then
     * stops mattering: the response, the parse and the chart render are all
     * fixed-size whether the run is three minutes or three days old.
     */
    bins?: number
}): Promise<LiveCurrentHistory> =>
    live.get('/current/history', {
        seconds: params.seconds,
        since: params.since,
        max_points: params.maxPoints,
        bins: params.bins,
    }).then(r => r.data as LiveCurrentHistory);
export const getAccumulatedCharge = () =>
    live.get('/current/accumulated').then(r => r.data as any);
export const getTotalAccumulatedCharge = () =>
    live.get('/current/total_accumulated').then(r => r.data as any);
export const resetTotalAccumulatedCharge = () =>
    api.post('/current/reset_total_accumulated');
export const setIpPortCurrent = (ip: string, port: string) =>
    api.post('/current/set_ip_port', { ip, port });
export const getIpCurrent = () =>
    api.get('/current/get_ip').then(res => res.data);
// The server answers a number; the pages hold the port as text.
export const getPortCurrent = () =>
    api.get('/current/get_port').then(res => (res.data === null || res.data === undefined ? '' : String(res.data)));
export const connectCurrent = () =>
    api.post('/current/connect');
export const getConnectedCurrent = () =>
    live.get('/current/is_connected').then(r => r.data as any);

// Current module management APIs
export const getCurrentModuleType = () =>
    api.get('/current/module_type').then(res => res.data);
export const setCurrentModuleType = (moduleType: string) =>
    api.post('/current/module_type', { module_type: moduleType });
export const getCurrentModuleSettings = () =>
    api.get('/current/module_settings').then(res => res.data);
export const updateCurrentModuleSettings = (settings: any) =>
    api.post('/current/module_settings', settings);
export const getCurrentStatus = () =>
    live.get('/current/status').then(r => r.data as any);

// The current modules this installation can use: the built-in ones and the
// laboratory's own plug-ins (server/app/hardware/current/registry.py).
export interface CurrentModuleField {
    key: string;
    label: string;
    type: 'number' | 'text' | 'choice' | 'boolean';
    default: number | string | boolean;
    unit?: string;
    help?: string;
    choices?: string[];
    minimum?: number;
    maximum?: number;
}
export type CurrentModuleValues = Record<string, number | string | boolean>;
export interface CurrentModuleInfo {
    key: string;
    label: string;
    /** One line for the list of modules. */
    description: string;
    single_channel: boolean;
    builtin: boolean;
    /** Drawn from `schema` rather than by a hand-written card. */
    generic_settings: boolean;
    schema: CurrentModuleField[];
    source: string;
    /** False for a plug-in that could not be loaded; `error` says why. */
    available: boolean;
    error: string | null;
}
export interface CurrentModuleList {
    modules: CurrentModuleInfo[];
    active: string;
    /** Why the chosen module is not the one measuring, when it is not. */
    active_error: string | null;
    plugins_dir: string;
}
export interface CurrentPluginSettings {
    module_type: string;
    label: string;
    schema: CurrentModuleField[];
    settings: CurrentModuleValues;
    active: boolean;
    last_error: string | null;
}
export const getCurrentModules = () =>
    api.get('/current/modules').then(res => res.data as CurrentModuleList);
export const getCurrentPluginSettings = (key: string) =>
    api.get(`/current/modules/${encodeURIComponent(key)}/settings`).then(res => res.data as CurrentPluginSettings);
export const updateCurrentPluginSettings = (key: string, values: CurrentModuleValues) =>
    api.post(`/current/modules/${encodeURIComponent(key)}/settings`, values)
        .then(res => res.data as { message: string; settings: CurrentModuleValues; warning?: string });

// List serial ports detected on the DAQ host (for the RBD 9103 port picker)
export const getSerialPorts = () =>
    api.get('/current/serial_ports').then(res => res.data);

// ── Current monitors (server/app/hardware/current/monitors.py) ──────────────
// Every current read: the charge source (integrated into the run's charge)
// first, then the others (collimators, slits), each with its own label.
export interface CurrentMonitor {
    id: string;
    label: string;
    module_type: string;
    module_label: string;
    settings: CurrentModuleValues;
    enabled: boolean;
    connected: boolean;
    /** µA: one value, or one per channel ("0".."3"). */
    reading: number | Record<string, number> | null;
    at: number | null;
    error: string | null;
    unit: string;
    is_charge_source: boolean;
    slug: string;
    charge_channel?: number | null;
    /** Its readings are columns of stats.csv (the charge source is logged in current.txt). */
    stats?: boolean;
}
export interface CurrentMonitorList {
    monitors: CurrentMonitor[];
    charge_source: string | null;
    running: boolean;
}
export const getCurrentMonitors = () =>
    api.get('/current/monitors').then(res => res.data as CurrentMonitorList);
export const addCurrentMonitor = (body: { label: string; module_type: string; settings: CurrentModuleValues }) =>
    api.post('/current/monitors', body).then(res => res.data as { monitor: CurrentMonitor });
export const updateCurrentMonitor = (id: string, body: { label?: string; settings?: CurrentModuleValues; enabled?: boolean; stats?: boolean }) =>
    api.put(`/current/monitors/${encodeURIComponent(id)}`, body).then(res => res.data as { monitor: CurrentMonitor });
/** `force`: remove it although alert rules watch it (the server first says which). */
/** The alert rules watching a monitor: asked before removing it. */
export const getCurrentMonitorRules = (id: string) =>
    api.get(`/current/monitors/${encodeURIComponent(id)}/rules`).then(res => (res.data?.rules ?? []) as string[]);

export const removeCurrentMonitor = (id: string, force = false) =>
    api.delete(`/current/monitors/${encodeURIComponent(id)}${force ? '?force=1' : ''}`).then(res => res.data);
export const setChargeSource = (id: string) =>
    api.post('/current/charge_source', { id }).then(res => res.data as { message: string });

// Get boards JSON
export const getSetting = (id: string, setting: string) =>
    api.get(`/digitizer/${id}/${setting}`).then(res => res.data);

// Saves a register in the board's configuration (applied at the next run).
export const setSetting = (id: string, setting: string, value: string) =>
    api.post(`/digitizer/${id}/setting/${encodeURIComponent(setting)}`, { value: Number(value), online: false });

// ── Online tuning ───────────────────────────────────────────────────────────
// Saves the register to the board's configuration and, with `online`, writes it
// to the board as well so the change takes effect immediately. The save always
// happens; `written` says whether the board itself took it, and `reason`
// explains a refusal (a register that is not safe to move mid-acquisition, a
// disconnected board).
export type ApplySettingResult = {
    saved: boolean;
    written: boolean;
    reason: string;
    via: 'run' | 'probe' | '';
    address: string;
    value: string;
};

export const applySetting = (id: string, setting: string, value: number, online: boolean) =>
    api.post(`/digitizer/${id}/setting/${setting}`, { value, online })
        .then(res => res.data as ApplySettingResult);

// Registers this board allows to be changed while it is acquiring, as
// {"0x106C": "Trigger Threshold"}. Used to mark the fields before anything is sent.
export const getOnlineRegisters = (id: string) =>
    api.get(`/digitizer/${id}/online_registers`)
        .then(res => res.data as { dpp: string; registers: Record<string, string> });

export const getPolarity = (id: string, channel: string) =>
    api.get(`/digitizer/polarity/${id}/${channel}`).then(res => res.data);

export const setPolarity = (id: string, channel: string, value: string) =>
    api.post(`/digitizer/polarity/${id}/${channel}`, { value: Number(value) });

export const getChannelEnabled = (id: string, channel: string) =>
    api.get(`/digitizer/channel/${id}/${channel}`).then(res => res.data);

export const setChannelEnabled = (id: string, channel: string, value: string) =>
    api.post(`/digitizer/channel/${id}/${channel}`, { value: Number(value) });

export const getBoardSettings = (id: string) =>
    api.get(`/digitizer/${id}/registers`).then(res => res.data);

export const getBoardConnectivity = () =>
    live.get('/digitizer/connectivity').then(r => r.data as any);

// ── Board discovery ─────────────────────────────────────────────────────────
// The server probes the links (as CoMPASS does) and reports what is plugged in.
// Scanning runs in the background because a full sweep is hundreds of probes:
// start it, then poll the status until it is no longer 'running'.
export type ScanOptions = {
    usb: { enabled: boolean; links: number };
    optical: { enabled: boolean; links: number; nodes: number };
    a4818: { enabled: boolean; pids: string[]; nodes: number };
    vme: { enabled: boolean; link_type: string; link_num: string; start: string; end: string; step: string };
};

export type DiscoveredBoard = {
    model: string;
    serial: string;
    channels: number;
    adc_bits: number;
    roc_firmware: string;
    amc_firmware: string;
    dpp: string | null;
    link_type: string;
    link_num: string;
    /** Its node on the optical chain (0 on USB and behind a VME bridge). */
    node?: number;
    /** A free WebDAQ id to suggest: not the node (two boards behind one bridge are both node 0). */
    id: number;
    vme: string;
    already_configured: boolean;
};

export type ScanStatus = {
    status: 'idle' | 'running' | 'done' | 'cancelled' | 'error';
    message: string;
    progress: { done: number; total: number };
    elapsed: number;
    eta: number | null;
    found: DiscoveredBoard[];
    errors: string[];
};

export const startBoardScan = (options: ScanOptions) =>
    api.post('/digitizer/scan', options).then(res => res.data as ScanStatus);

export const getBoardScanStatus = () =>
    api.get('/digitizer/scan').then(res => res.data as ScanStatus);

export const cancelBoardScan = () =>
    api.post('/digitizer/scan/cancel').then(res => res.data as ScanStatus);

export const getA4818Pids = () =>
    api.get('/digitizer/scan/a4818').then(res => res.data as { pids: string[] });

// The series of one metric, for a dashboard card. `entityName` is a metric
// path ("lab.vacuum.pressure"), read through the generic route; the fixed
// names of older cards ("terminal_voltage") are read as the path they stood for (seriesRoute).
export const getMetricData = (entityName: string, from: string = '-10s', until: string = 'now') =>
    api.get(seriesRoute(entityName), { params: { from, until } }).then(res => res.data);

// Board status monitoring
export const getBoardStatus = () =>
    live.get('/experiment/get_board_status').then(r => r.data as any);

// Refresh board connections
export const refreshBoardConnections = () =>
    api.post('/experiment/refresh_board_connections');

// Auto-restart on board failure
export const getAutoRestart = () =>
    api.get('/experiment/get_auto_restart').then(res => res.data);

export const setAutoRestart = (enabled: boolean, delay?: number) =>
    api.post('/experiment/set_auto_restart', { enabled, delay });

export const getRestartStatus = () =>
    api.get('/experiment/get_restart_status').then(res => res.data);

// Telegram notification settings
export const getTelegramSettings = () =>
    api.get('/experiment/get_telegram_settings').then(res => res.data);

export const setTelegramSettings = (settings: { enabled?: boolean; bot_token?: string; chat_id?: string }) =>
    api.post('/experiment/set_telegram_settings', settings);

export const testTelegram = () =>
    api.post('/experiment/test_telegram');

// Stats/Graphite path management APIs
export const getStatsPaths = () =>
    api.get('/stats/paths').then(res => res.data);

export const addStatsPath = (path: string, alias?: string, unit?: string) =>
    api.post('/stats/paths', { path, alias, unit }).then(res => res.data);

// Whether the place the metrics are kept is answering — WebDAQ's built-in
// store or the Graphite server — for the status light on the page.
export const getStatsConnection = () =>
    api.get('/stats/connection').then(res => res.data as MetricConnection & {
        host: string; port: number | null;
    });

export const removeStatsPath = (path: string) =>
    api.delete(`/stats/paths/${path}`).then(res => res.data);

export const updateStatsPath = (path: string, alias?: string, enabled?: boolean, unit?: string) =>
    api.put(`/stats/paths/${path}`, { alias, enabled, unit }).then(res => res.data);

// The metrics the experiment pinned to the top of the Stats page, in order.
// Each refers to a monitored metric and comes back with its name and unit.
export const getPinnedMetrics = () =>
    api.get('/stats/pinned').then(res => res.data.pinned as import('@/lib/pinned-metrics').PinnedMetric[]);

export const setPinnedMetrics = (pinned: import('@/lib/pinned-metrics').PinRequest[]) =>
    api.put('/stats/pinned', { pinned }).then(res => res.data.pinned as import('@/lib/pinned-metrics').PinnedMetric[]);

export const getStatsMetricLastValue = (metric: string, from: string = '-10s') =>
    api.get(`/stats/metric/${metric}/last`, { params: { from } }).then(res => res.data);

// Recent history of one metric, as [[timestamp, value], …] — used for the
// trend line on a metric card.
// `from`/`until` are Graphite offsets: seconds are "s", minutes are "min"
// (plain "m" is not a unit and the server answers 400).
export const getStatsMetricSeries = (metric: string, from: string = '-30min', until: string = 'now') =>
    api.get(`/stats/metric/${metric}`, { params: { from, until } })
        .then(res => res.data as [string, number | null][]);

// One level of the Graphite metric tree, so metrics can be picked instead of
// typed. `prefix` opens a branch; `search` matches anywhere in the tree.
export type MetricNode = { path: string; is_leaf: boolean };

export const browseMetrics = (prefix = '', search = '') =>
    api.get('/stats/browse', { params: { prefix, search } })
        .then(res => res.data as { nodes: MetricNode[]; prefix: string });

export const startStatsRun = (runNumber: number) =>
    api.post(`/stats/run/${runNumber}/start`).then(res => res.data);

export const stopStatsRun = () =>
    api.post('/stats/run/stop').then(res => res.data);

export const getStatsRunStatus = () =>
    live.get('/stats/run/status').then(r => r.data as any);

// Where the beam current is pushed: the Carbon port of the one Graphite server
// (Settings → Monitoring). `legacy` is the address conf/current.json used to
// have for it, when that names another server, so the page can say so once.
export type CurrentGraphiteTarget = {
    /** 'builtin': WebDAQ's own store, and graphite_host is empty. */
    backend?: MetricBackend;
    graphite_host: string;
    graphite_port: number;
    legacy: { host: string; port: number } | null;
};

export const getCurrentGraphiteConfig = () =>
    api.get('/current/graphite_config').then(res => res.data as CurrentGraphiteTarget);

// ─── Monitoring servers (Graphite and Grafana) ──────────────────────────────
export type DetectedGraphite = { host: string; web_port: number | null; carbon_port: number | null };
export type DetectedGrafana = { url: string; version: string; database: string };
export type MonitoringDetection = {
    graphite: DetectedGraphite[];
    grafana: DetectedGrafana[];
    hosts: string[];
    unresolved: string[];
    elapsed_s: number;
};

/** Probe the known hosts for Graphite and Grafana; takes a few seconds at most. */
export const detectMonitoringServers = () =>
    api.get('/monitoring/detect', { timeout: 15000 }).then(res => res.data as MonitoringDetection);

/** The port on which the built-in store takes Graphite (Carbon) lines. */
export type MetricListenerStatus = {
    /** The settings ask for it (built-in store, not switched off). */
    enabled: boolean;
    /** This server opened it. */
    listening: boolean;
    /** The DAQ server was started normally (not by a test or a command), so
     *  the port is its to open. */
    running?: boolean;
    host: string;
    port: number;
    /** Why it is not open, in words (the port is taken, ...). */
    error: string | null;
    connections: number;
    lines: number;
    accepted: number;
    rejected: number;
    /** Epoch seconds of the last value taken, null if none yet. */
    last_point: number | null;
};

export type MetricStoreInfo = {
    path: string;
    exists: boolean;
    size_bytes: number;
    metrics: number | null;
    pending: number;
    retention: Retention;
    last_write: number | null;
    error: string | null;
    counters: Record<string, number>;
};

export type MonitoringStatus = {
    /** Where the series are kept. Missing from a server older than the choice. */
    backend?: MetricBackend;
    builtin?: { store: MetricStoreInfo | null; listener: MetricListenerStatus };
    graphite: { reachable: boolean; host: string; port: number | null };
    carbon: { reachable: boolean; host: string; port: number };
    // rules_status: HTTP status of the alert-rule list (401/403: token missing or refused).
    grafana: { reachable: boolean; url: string; version: string; rules_status?: number | null; has_token?: boolean };
};

export const getMonitoringStatus = () =>
    api.get('/monitoring/status').then(res => res.data as MonitoringStatus);

export type MetricSettings = {
    metric_backend: MetricBackend;
    graphite_host: string;
    graphite_port: number;
    carbon_port: number;
    graphite_prefix: string;
    listener_enabled: boolean;
    /** '127.0.0.1': this computer only; '0.0.0.0': other computers too. */
    listener_host: string;
    listener_port: number;
    retention: Retention;
    retention_limits: RetentionLimits;
};

export const getStatsGraphiteConfig = () =>
    api.get('/stats/graphite_config').then(res => res.data as MetricSettings);

/** Save any part of where rates and trends are kept (Settings → Monitoring).
 *  The answer says whether the built-in store's port could be opened. */
export const saveMetricSettings = (settings: Partial<Omit<MetricSettings, 'retention_limits'>>) =>
    api.post('/stats/graphite_config', settings).then(res => res.data as {
        graphite_prefix: string; metric_backend: MetricBackend; listener: MetricListenerStatus;
    });

// Rate sampling cadence. One caendaq tick samples the counters, differences
// them and pushes to Graphite, so stats_interval_ms is simultaneously the
// refresh rate, the averaging window and the Graphite resolution — it is not
// just a UI poll rate. stats_first_interval_ms paces only the opening tick of a
// run, so a long window still shows numbers a couple of seconds after Start.
export interface StatsSampling {
    stats_interval_ms: number;
    stats_first_interval_ms: number;
    min_ms: number;
    max_ms: number;
    /** What the RUNNING collector uses; null when no run is active. */
    active_interval_ms: number | null;
}

export const getStatsSampling = (): Promise<StatsSampling> =>
    api.get('/stats/sampling').then(res => res.data);

// Persisted for the next run AND applied to a live one. The server clamps, so
// use the values in the response rather than what was requested.
export const setStatsSampling = (
    stats_interval_ms?: number, stats_first_interval_ms?: number): Promise<StatsSampling> =>
    api.post('/stats/sampling',
             { ...(stats_interval_ms !== undefined ? { stats_interval_ms } : {}),
               ...(stats_first_interval_ms !== undefined ? { stats_first_interval_ms } : {}) })
       .then(res => res.data);

// ── PSI ELOG ────────────────────────────────────────────────────────────────
// The server talks to ELOG with a shared service account; entries are signed
// with the WebDAQ user's name through the Author attribute.
export type ElogEntry = {
    id: number;
    text: string;
    attributes: Record<string, string>;
    attachments: string[];
    author: string;
    subject: string;
    type: string;
    date: string;
    when: string;
    encoding: string;
    in_reply_to: string;
    reply_to: string;
};

export type ElogEntryList = {
    entries: ElogEntry[];
    total: number;
    offset: number;
    limit: number;
    has_more: boolean;
};

export type ElogSettings = {
    enabled: boolean;
    url: string;
    user: string;
    password: string;          // masked by the server, never the real one
    default_attributes: Record<string, string>;
    configured: boolean;
    available: boolean;        // whether py_elog is installed on the server
    install_hint?: string;     // how to install it here (server/app/utils/platform_hints.py)
    default_author?: string;
};

export const getElogSettings = () =>
    api.get('/elog/settings').then(res => res.data as ElogSettings);

export const setElogSettings = (settings: {
    enabled?: boolean; url?: string; user?: string; password?: string;
    default_attributes?: Record<string, string>;
}) => api.post('/elog/settings', settings).then(res => res.data);

/** An ELOG brought into the logbook (server/app/services/elog_import.py). */
export type ElogImportState = {
    state: 'idle' | 'running' | 'done' | 'failed';
    source?: 'files' | 'server';
    done?: number;
    total?: number;
    message?: string;
    imported?: number;
    skipped?: number;
    attachments?: number;
    warnings?: string[];
};

export const getElogImport = () =>
    api.get('/elog/import').then(res => res.data as ElogImportState);

/** The logbook folder as a .zip, or its .log files; or the ELOG server of Settings → ELOG. */
export const startElogImport = (files: File[] | 'server') => {
    if (files === 'server') return api.post('/elog/import', { source: 'server' }).then(res => res.data as ElogImportState);
    const form = new FormData();
    files.forEach((f) => form.append('files', f));
    return api.post('/elog/import', form, { timeout: 0 }).then(res => res.data as ElogImportState);
};

export const testElogConnection = () =>
    api.post('/elog/test').then(res => res.data as { success: boolean; message: string });

export type GrafanaSettings = {
    url: string;
    api_key: string;           // masked by the server, never the real one
    configured: boolean;
};

export const getGrafanaSettings = () =>
    api.get('/grafana/settings').then(res => res.data as GrafanaSettings);

export const setGrafanaSettings = (settings: {
    url?: string; api_key?: string; clear_api_key?: boolean;
}) => api.post('/grafana/settings', settings).then(res => res.data);

export const testGrafanaConnection = () =>
    api.post('/grafana/test').then(res => res.data as { success: boolean; message: string });

// ─── Board health ────────────────────────────────────────────────────────────
// Every readout counter caendaq keeps per board for the run. Counters are
// cumulative and reset at each run start; null means the installed caendaq build
// does not report that one.
export type BoardCounters = {
    buffers_read: number | null;
    bytes_read: number | null;
    bytes_written: number | null;
    blocks_dropped: number | null;
    comm_errors: number | null;
    events_decoded: number | null;
    /** Blocks the online decoder skipped while behind: missing from the spectra, present in the file. */
    decode_dropped?: number | null;
    /** Events without a time stamp or energy word (Board Configuration 0x8000 bits 18/19 off). */
    incomplete_events?: number | null;
    board_failures: number | null;
    failed: boolean;
};

export type BoardDiagnostics = {
    running: boolean;
    boards: Record<string, BoardCounters>;
    fail_meaning: string;
};

export const getBoardDiagnostics = () =>
    api.get('/experiment/board_diagnostics').then(res => res.data as BoardDiagnostics);

// ─── Notifications: transports and alert rules ───────────────────────────────
export type TransportSettings = {
    enabled: boolean;
    configured: boolean;
    // Telegram
    bot_token?: string;        // masked by the server, never the real one
    chat_id?: string;
    // Zulip
    site?: string;
    bot_email?: string;
    api_key?: string;          // masked by the server, never the real one
    stream?: string;
    topic?: string;
};

export type AlertRule = {
    id: string;
    /** 'measurement' is the rule made with the rule builder (lib/alarm-rules.ts). */
    type: 'board_failure' | 'stalled_buffers' | 'beam_current' | 'graphite_metric' | 'measurement';
    name: string;
    enabled: boolean;
    transports: string[];
    params: Record<string, string | number | boolean | null | string[]>;
    severity?: 'info' | 'warning' | 'critical';
    /** 0: said once; otherwise repeated until acknowledged. */
    repeat_seconds?: number;
    on_critical?: 'none' | 'mark_run' | 'stop_run';
};

export type AlertRuleType = {
    type: AlertRule['type'];
    name: string;
    description: string;
    params: Record<string, string | number | boolean | null | string[]>;
};

export type AlertStatus = {
    watching: boolean;
    notify_recovery: boolean;
    transports_ready?: Record<string, boolean>;
    /** Rules the server could not understand, kept rather than dropped silently. */
    rejected_rules?: { rule: unknown; reason: string }[];
    load_error?: string;
    rules: {
        id: string;
        alerting: boolean;
        /** False when every destination of this rule is off or unconfigured. */
        deliverable: boolean;
        transports_not_ready: string[];
        /** True when the rule has had nothing to measure (no reading, no metric). */
        unmeasured: boolean;
        unmeasured_for: number | null;
        subjects: Record<string, {
            latched: boolean;
            value: number | string | null;
            last_fired: number | null;
        }>;
    }[];
};

export const getNotificationTransports = () =>
    api.get('/notifications/transports')
        .then(res => res.data as { telegram: TransportSettings; zulip: TransportSettings });

export const setTelegramTransport = (settings: {
    enabled?: boolean; bot_token?: string; chat_id?: string; clear_bot_token?: boolean;
}) => api.post('/notifications/transports/telegram', settings).then(res => res.data);

export const setZulipTransport = (settings: {
    enabled?: boolean; site?: string; bot_email?: string; api_key?: string;
    stream?: string; topic?: string; clear_api_key?: boolean;
}) => api.post('/notifications/transports/zulip', settings).then(res => res.data);

export const testNotificationTransport = (transport: 'telegram' | 'zulip') =>
    api.post(`/notifications/transports/${transport}/test`)
        .then(res => res.data as { success: boolean; message: string });

export const getAlertRules = () =>
    api.get('/notifications/rules').then(res => res.data as {
        rules: AlertRule[]; types: AlertRuleType[]; status: AlertStatus;
    });

export const addAlertRule = (rule: Partial<AlertRule>) =>
    api.post('/notifications/rules', rule).then(res => res.data as { rule: AlertRule });

export const updateAlertRule = (id: string, changes: Partial<AlertRule>) =>
    api.put(`/notifications/rules/${id}`, changes).then(res => res.data as { rule: AlertRule });

export const deleteAlertRule = (id: string) =>
    api.delete(`/notifications/rules/${id}`).then(res => res.data);

export const setNotificationSettings = (settings: { notify_recovery?: boolean }) =>
    api.post('/notifications/settings', settings).then(res => res.data);

export const getAlertStatus = () =>
    api.get('/notifications/status').then(res => res.data as AlertStatus);

export const setAlertWatcher = (action: 'start' | 'stop') =>
    api.post('/notifications/watcher', { action })
        .then(res => res.data as { message: string; status: AlertStatus });

// ─── What happened while nobody was looking ──────────────────────────────────
export type AlertEvent = {
    id: string;
    at: number;                       // epoch seconds
    kind: 'alert' | 'recovery' | 'info';
    title: string;
    lines: string[];
    rule_id: string;
    rule_type: string;
    subject: string;
    run_number: number | null;
    deliveries: Record<string, boolean>;
    seen: boolean;
};

export type AlertEventSummary = {
    unseen: number;
    total: number;
    latest: AlertEvent | null;
    undelivered: number;              // unseen events that reached nobody
};

export const getAlertEvents = (params: { limit?: number; kind?: string; unseen?: boolean } = {}) =>
    api.get('/notifications/events', { params }).then(res => res.data as {
        events: AlertEvent[]; summary: AlertEventSummary;
    });

export const getAlertEventSummary = () =>
    api.get('/notifications/events/summary').then(res => res.data as AlertEventSummary);

export const markAlertEventsSeen = (ids?: string[]) =>
    api.post('/notifications/events/seen', ids ? { ids } : {})
        .then(res => res.data as { marked: number; summary: AlertEventSummary });

export const clearAlertEvents = () =>
    api.delete('/notifications/events').then(res => res.data as { removed: number });

// ─── Recovery: the fix offered next to the problem ───────────────────────────
export type RecoveryAction = {
    name: string;
    label: string;
    description: string;
    ok: boolean;                      // whether that subsystem looks healthy now
    detail: string;
    enabled: boolean;                 // false while a run makes it unsafe
    blocked_reason: string;
};

// ── The System page (server/app/routes/diagnostics.py) ───────────────────────

/** The report; `Date.now()` goes with it so the server can compare the clocks. */
export const getDiagnostics = (fresh = false) =>
    api.get('/diagnostics', { params: { now: Date.now(), ...(fresh ? { fresh: 1 } : {}) } })
        .then(res => res.data as DiagnosticReport);

export const getDiagnosticsSummary = () =>
    api.get('/diagnostics/summary').then(res => res.data as DiagnosticSummary);

/** Whether "Restart server" can be offered here, and if not why (administrators of the installation). */
export type RestartState = {
    possible: boolean;
    /** What keeps the server running: service, container, terminal, background, hand. */
    kind: string;
    message: string | null;
    /** The command that installs the service, where the server was started by hand. */
    command: string | null;
    run_going: boolean;
};

export const getRestartState = () =>
    api.get('/diagnostics/restart').then(res => res.data as RestartState);

/**
 * Restart the DAQ server. It answers, stops cleanly and is started again by
 * its supervisor; the pages wait for it (ServerGate) and nobody is logged out.
 */
export const restartServer = (confirmRun = false) =>
    api.post('/diagnostics/restart', confirmRun ? { confirm_run: true } : {}).then(res => {
        noteRestartAsked();
        return res.data as { restarting: boolean; during_run: boolean };
    });

/** The end of the server's log, as it is on the DAQ computer (operators). */
export const getServerLog = () =>
    api.get('/api/server-control', { params: { logs: 1 } })
        .then(res => res.data as { log: string; logSize: number; truncated: boolean });

export const setDiskWarning = (gigabytes: number) =>
    api.put('/diagnostics/settings', { disk_warning_gb: gigabytes })
        .then(res => res.data as { disk_warning_gb: number });

export const checkDatabases = () =>
    api.post('/diagnostics/database-check').then(res => res.data as { databases: DatabaseCheck[] });

export const getSupportBundlePlan = () =>
    api.get('/diagnostics/bundle').then(res => res.data as BundlePlan);

export const downloadSupportBundle = () =>
    api.post('/diagnostics/bundle', {}, { responseType: 'blob', params: { now: Date.now() } })
        .then(res => ({ blob: res.data as Blob, disposition: (res.headers?.['content-disposition'] ?? null) as string | null }));

export const getRecoveryActions = () =>
    api.get('/recovery/actions').then(res => res.data as { actions: RecoveryAction[] });

export const runRecoveryAction = (name: string) =>
    api.post(`/recovery/actions/${name}`)
        .then(res => res.data as { success: boolean; message: string })
        .catch((e) => {
            const data = e?.response?.data;
            if (data && typeof data.message === 'string') return data as { success: boolean; message: string };
            throw e;
        });

export const getElogEntries = (params: { limit?: number; offset?: number; search?: string } = {}) =>
    api.get('/elog/entries', { params }).then(res => res.data as ElogEntryList);

export const getElogEntry = (id: number) =>
    api.get(`/elog/entries/${id}`).then(res => res.data as ElogEntry);

export const getElogAttributes = () =>
    api.get('/elog/attributes').then(res => res.data as {
        names: string[]; defaults: Record<string, string>; author: string;
    });

// One field of the logbook's entry form, as the ELOG server itself defines it.
// 'fixed' fields are filled in by ELOG and shown read-only; 'select' and 'radio'
// only accept a value from `options`.
export type ElogField = {
    name: string;               // the form field name ELOG posts back
    label: string;              // the human name, matching an entry's attributes
    type: 'text' | 'select' | 'radio' | 'checkbox' | 'fixed';
    options: string[];
    required: boolean;
    conditional: boolean;       // choosing this reloads the rest of the form
    value: string;              // ELOG's own default, if any
};

export const getElogFields = (condition: Record<string, string> = {}) =>
    api.get('/elog/fields', { params: condition }).then(res => res.data as {
        fields: ElogField[];
        source: 'form' | 'entries';   // read from the logbook, or guessed from old entries
        defaults: Record<string, string>;
        author: string;
    });

export type ElogRunSummary = {
    run_number: number;
    start_time: string | null;
    end_time: string | null;
    run_type: string | null;
    target_name: string | null;
    accumulated_charge: number | null;
    flag: string | null;
    complete: boolean;
};

export const getElogRuns = (limit = 50) =>
    api.get('/elog/runs', { params: { limit } }).then(res => res.data as { runs: ElogRunSummary[] });

export const getElogRunDraft = (runNumber: number) =>
    api.get(`/elog/run_draft/${runNumber}`).then(res => res.data as {
        run_number: number;
        text: string;
        attributes: Record<string, string>;
        // Which inputs the draft could actually find, so the composer can say
        // when a run has, say, no current log.
        sources: {
            database: boolean; directory: boolean; metadata: boolean;
            current: boolean; stats: boolean; rois: boolean;
        };
    });

export const postElogEntry = (entry: {
    text: string;
    attributes: Record<string, string>;
    reply_to?: number | null;
    encoding?: string;
    suppress_email?: boolean;
}, files: File[] = []) => {
    if (files.length === 0) {
        return api.post('/elog/entries', entry).then(res => res.data as { id: number; message: string });
    }
    // With attachments the attributes travel as a JSON field beside the files.
    const form = new FormData();
    form.append('text', entry.text);
    form.append('attributes', JSON.stringify(entry.attributes));
    if (entry.reply_to) form.append('reply_to', String(entry.reply_to));
    if (entry.encoding) form.append('encoding', entry.encoding);
    if (entry.suppress_email) form.append('suppress_email', 'true');
    files.forEach(file => form.append('attachments', file));
    return api.post('/elog/entries', form).then(res => res.data as { id: number; message: string });
};

// Attachments are proxied: the browser holds a WebDAQ token, not an ELOG session.
export const getElogAttachment = (url: string) =>
    api.get('/elog/attachment', { params: { url }, responseType: 'blob' })
        .then(res => res.data as Blob);

export default api;

// ─── Online coincidences ─────────────────────────────────────────────────────
// Gates are sentences: "spectrum of <channels> in coincidence with (or vetoed
// by) <partners> within ±window ns". Board ids are WebDAQ board ids.
export type CoincChannel = { board: string; channel: number };
export type CoincGate = {
    id: string;
    name: string;
    enabled: boolean;
    channels: CoincChannel[];
    partners: CoincChannel[];
    mode: 'coincidence' | 'anticoincidence';
    window_ns: number;
    min_partners: number;
    dt_range_ns: number;
    matrix: boolean;
    // Sum spectrum (coincidence gates): the calibrated energy of each hit that
    // passes plus its partners', in keV, on sum_max_kev / sum_bin_kev bins.
    sum: boolean;
    sum_partners: 'all' | 'nearest';
    sum_max_kev: number;
    sum_bin_kev: number;
    // Energy conditions, null when off.
    channel_energy: CoincEnergyWindow | null;   // the gated hit
    partner_energy: CoincEnergyWindow | null;   // a partner, for it to count
    sum_energy: CoincEnergyWindow | null;       // hit + counted partners, keV
    match_kev: number | null;                   // a partner counts within ± this of the hit
    write: boolean;                             // accepted coincidences go to the coincidence file
};
export type CoincEnergyWindow = { low: number | null; high: number | null; unit: 'keV' | 'ADC' };
export type CoincConfig = {
    version: number;
    /** What the gates are, as a tag: sent back as baseRevision with a change. */
    revision?: string;
    latency_ms: number;
    offsets_ns: Record<string, number>;   // 'board:channel' -> ns
    raw_data: boolean;                    // false: saved runs keep the coincidence file only
    coincidence_file: boolean;            // saved runs write the coincidence file (gates with write)
    gates: CoincGate[];
};
export type CoincFileStatus = {
    writing: boolean;
    file?: string;
    files?: string[];
    parts?: number;
    events: number;
    hits: number;
    bytes: number;
    raw_data: boolean;
    held_readout: boolean;
    error: string | null;
    losses?: CoincLosses;
};
export type CoincLosses = {
    late: number; dropped: number; skipped_blocks: number;
    stalled: number; untimed: number;
};
export type CoincGateStatus = {
    id: string;
    singles: number;
    passed: number;
    fraction: number | null;
    rate: number;
    singles_rate: number;
    per_channel: Record<string, { singles: number; passed: number }>;
    pairs_skipped: number;
    restarted: number | null;       // a calibration under an energy condition changed
    sum: null | {
        filling: boolean;
        entries: number;
        overflow: number;
        underflow: number;
        missing: string[];          // 'board:channel' without an energy calibration
        since: number;
        restarted: boolean;         // emptied because a calibration changed
        bins: number;
        bin_kev: number;
        max_kev: number;
    };
};
export type CoincStatus = {
    running: boolean;
    /** Save is "coincidences" and the next run cannot keep only the coincidence file: why. */
    start_refused?: string | null;
    gates: CoincGateStatus[];
    problems: Record<string, string[]>;
    warnings?: Record<string, string[]>;   // one output of the gate is off; the rest works
    domains: { name: string; boards: string[]; pending: number; late: number; overflow: number; memory_mb: number }[];
    dropped: number;
    skipped_blocks: number;
    losses?: CoincLosses;
    file?: CoincFileStatus | null;
    raw_data_off?: boolean;
    clock_domains: Record<string, string>;
    since: number | null;
};
export const getCoincConfig = () =>
    api.get('/coincidences/config').then(res => res.data as CoincConfig);
/** `baseRevision`: the revision the change was made on; the server refuses
 *  (409, code 'stale') when the gates changed since. */
export const putCoincConfig = (cfg: CoincConfig, baseRevision?: string) =>
    api.put('/coincidences/config', baseRevision ? { ...cfg, baseRevision } : cfg).then(res => res.data as CoincConfig);
export const getCoincStatus = () =>
    live.get('/coincidences/status').then(r => r.data as CoincStatus);
export const resetCoincidences = () =>
    api.post('/coincidences/reset').then(res => res.data);
export const alignCoincGate = (gateId: string) =>
    api.post(`/coincidences/${gateId}/align`).then(res => res.data as { offsets_ns: Record<string, number>, revision_before?: string, revision?: string });
export const getCoincSpectrum = (gateId: string, boardId: string, channel: number) =>
    live.get(`/coincidences/${gateId}/spectrum/${boardId}/${channel}`, {}, spectrum).then(r => r.data as any);
// partner: 'board:channel' or '*' (all partners together)
export const getCoincDt = (gateId: string, boardId: string, channel: number | '*', partner: string) =>
    live.get(`/coincidences/${gateId}/dt/${boardId}/${channel}/${encodeURIComponent(partner)}`, {}, spectrum).then(r => r.data as any);
export const getCoincSum = (gateId: string) =>
    live.get(`/coincidences/${gateId}/sum`, {}, spectrum).then(r => r.data as any);
export const getCoincMatrix = (gateId: string) =>
    live.get(`/coincidences/${gateId}/matrix`, {}, spectrum).then(r => r.data as any);
// Time between consecutive hits of one channel (log time axis).
export const getIntervalHistogram = (boardId: string, channel: number) =>
    live.get(`/histograms/${boardId}/${channel}/interval`, {}, spectrum).then(r => r.data as any);

// ─── Energy calibration (E = offset + slope × channel) ──────────────────────
export type CalibPoint = { channel: number; channel_error?: number; energy: number; line?: string; fwhm?: number };
export type CalibChannel = { offset: number; slope: number; calibrated: boolean; points: CalibPoint[]; updated?: string | null };
export type CalibStatus = Record<string, { offset: number; slope: number; calibrated: boolean }[]>;
export type PeakFit = { centroid: number; centroid_error: number; sigma: number; fwhm: number; area: number; chi2_ndf: number; range: [number, number] };
export type CalibSolution = { offset: number; slope: number; residuals: number[]; method: string };
export type ReferenceLine = { name: string; energy: number };
export const getCalibStatus = () =>
    api.get('/calib/status').then(res => res.data as CalibStatus);
export const getChannelCalib = (boardId: string, channel: number) =>
    api.get(`/calib/${boardId}/${channel}`).then(res => res.data as CalibChannel);
export const saveChannelCalib = (boardId: string, channel: number, offset: number, slope: number, points?: CalibPoint[]) =>
    api.put(`/calib/${boardId}/${channel}`, { offset, slope, points }).then(res => res.data);
export const fitCalibPeak = (boardId: string, channel: number, xmin: number, xmax: number) =>
    api.post(`/calib/${boardId}/${channel}/fit`, { xmin, xmax }).then(res => res.data as PeakFit);
export const solveCalib = (points: CalibPoint[]) =>
    api.post('/calib/solve', { points }).then(res => res.data as CalibSolution);
export const getReferenceLines = () =>
    api.get('/calib/lines').then(res => res.data as ReferenceLine[]);
// The spectrum in channels, without the energy calibration (peak picking).
export const getRawHistogram = (boardId: string, channel: number, type: string = 'energy') =>
    api.get(`/histograms/${boardId}/${channel}/${type}`, { params: { raw: 1 } }).then(res => res.data);

// ─── Rates of the whole run (Data rates page) ───────────────────────────────
// points[i].b[boardId].ch[channel] = [events, pile-ups, lost, saturations] per
// second; .w = bytes/s to file. `since`+`generation` fetch only newer points
// while the server has not thinned its history (incremental: true).
export type RatePoint = { t: number; b: Record<string, { w: number; ch: Record<string, number[]> }> };
export type RateHistory = {
    run_start: number | null; generation: number; step_s: number; metrics: string[];
    incremental: boolean; running: boolean; points: RatePoint[];
};
export const getRateHistory = (since?: number, generation?: number) =>
    api.get('/experiment/rate_history', { params: since !== undefined ? { since, generation } : {} })
        .then(res => res.data as RateHistory);

// Metrics with a value in the last hour, without this DAQ's own rates.
export type RecentMetric = { path: string; value: number; timestamp: string; trend: number[] };
export const getRecentMetrics = (refresh = false) =>
    api.get('/stats/recent', { params: refresh ? { refresh: 1 } : {} })
        .then(res => res.data as { metrics: RecentMetric[]; scanned: number; truncated: boolean; window: string });

/** The beam current at the start of the running run ({current: null} when not known). */
export const getRunStartCurrent = () =>
    api.get('/current/run_start').then(res => res.data as { current: number | null; source: string | null });

/** The first run number above every recorded run and data directory. */
export const getNextFreeRun = () =>
    api.get('/experiment/next_free_run').then(res => Number(res.data?.run));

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

/**
 * The registers behind a board's live spectra: during a run the ones it
 * started with ('run'), between runs the saved configuration ('saved').
 * Same register shape as getBoardSettings.
 */
export const getRunRegisters = (id: string) =>
    api.get(`/digitizer/${id}/run_registers`).then(res => res.data as {
        source: 'run' | 'saved'
        run: number | null
        registers: Record<string, { value_hex: string; value_dec: number; name: string; channel: number; address: string }>
        /** During a run, per channel, the energy-scale fields written to the board since it started. */
        scale_changed?: Record<string, string[]>
    });

// Offline analysis uses the active experiment and its existing JWT session.
export interface AnalysisNodeSpec {
    label: string; group: string; description: string
    inputs: Record<string, string>; outputs: Record<string, string>
    params: Record<string, { label: string; default: number | string; type: 'number' | 'text'; options?: string[] }>
}
export interface AnalysisGraph {
    version: 1
    nodes: { id: string; kind: string; params: Record<string, number | string>; position: { x: number; y: number } }[]
    edges: { id: string; source: string; target: string; sourceHandle: string; targetHandle: string }[]
}
export interface AnalysisContext {
    examples: { id: string; name: string; description: string; setup: string[]; graph: AnalysisGraph }[]
    project_id: string; project_name: string; catalog: Record<string, AnalysisNodeSpec>
    workflow: AnalysisGraph | null; warning: string | null; active_workflow: SavedAnalysisWorkflow | null
    /** Why ROOT files cannot be read (uproot not installed), or null. */
    uproot_missing: string | null
    run_active: boolean
    /** The experiment's number run parameters, for nodes and filters that read one. */
    run_parameters?: { key: string; label: string; unit?: string }[]
}
export type AnalysisPlot = {
    node: string; title: string; kind: 'histogram'; edges: number[]
    series: { run: number; counts: number[]; variance?: number[] }[]; fit?: (number | null)[]
} | {
    node: string; title: string; kind: 'series' | 'time'; x_label: string; y_label: string
    points: { run: number; x: number; y: number; error: number }[]
}
export interface AnalysisResult {
    nodes: Record<string, unknown>; plots: AnalysisPlot[]; provenance: Record<string, unknown>
    workflow: AnalysisGraph; notes: string[]
    /** What the job had to assume or could not use (a missing unit, calibration, current alignment). */
    warnings?: string[]
}
export interface AnalysisJob {
    /** 'stopped': a run started while the job was going. */
    id: string; state: 'running' | 'done' | 'failed' | 'stopped'; node?: string; result?: AnalysisResult; message?: string
}
export interface AnalysisBatch {
    state: 'idle' | 'running' | 'done' | 'failed' | 'stopped'
    runs: { run: number; state: string; message: string }[]
}
export interface AnalysisSchema { files: { name: string; trees: { name: string; entries: number; branches: string[] }[] }[] }
export const getAnalysisContext = (): Promise<AnalysisContext> => api.get('/analysis/context').then(r => r.data)
export const executeAnalysis = (graph: AnalysisGraph): Promise<{ id: string }> => api.post('/analysis/execute', graph).then(r => r.data)
export const getAnalysisJob = (id: string): Promise<AnalysisJob> => api.get(`/analysis/jobs/${id}`).then(r => r.data)
export const getAnalysisSchema = (run: number): Promise<AnalysisSchema> => api.get(`/analysis/runs/${run}/schema`).then(r => r.data)
export const getAnalysisBatch = (): Promise<AnalysisBatch> => api.get('/analysis/conversions').then(r => r.data)
export const startAnalysisBatch = (runs: number[]) => api.post('/analysis/conversions', { runs })

export interface SavedAnalysisWorkflow { id: string; name: string; description: string; updated_at: string }
export const getAnalysisWorkflows = (): Promise<{ workflows: SavedAnalysisWorkflow[] }> => api.get('/analysis/workflows').then(r => r.data)
export const storeAnalysisWorkflow = (value: { name: string; description: string; graph: AnalysisGraph }, id?: string): Promise<SavedAnalysisWorkflow & { graph: AnalysisGraph }> =>
    (id ? api.put(`/analysis/workflows/${id}`, value) : api.post('/analysis/workflows', value)).then(r => r.data)
export const loadAnalysisWorkflow = (id: string): Promise<SavedAnalysisWorkflow & { graph: AnalysisGraph }> => api.post(`/analysis/workflows/${id}/load`).then(r => r.data)

// Saved analyses (reports): a finished result kept in the experiment, with versions.
export type AnalysisReportKind = 'yield' | 'target_scan' | 'efficiency' | 'calibration' | 'other'
export interface AnalysisReportSummary {
    id: string; name: string; kind: AnalysisReportKind; note: string; author: string
    created_at: string; updated_at: string
    versions: number; latest: number; runs: number[]; latest_author: string; latest_at: string
}
export interface AnalysisReport extends AnalysisReportSummary {
    history: { version: number; created_at: string; author: string; note: string; runs: number[] }[]
    version: { version: number; created_at: string; author: string; note: string; runs: number[]
               result: AnalysisResult; out_of_date: string[] }
}
export const getAnalysisReports = (): Promise<{ reports: AnalysisReportSummary[]; kinds: AnalysisReportKind[] }> =>
    api.get('/analysis/reports').then(r => r.data)
export const getAnalysisReport = (id: string, version?: number): Promise<AnalysisReport> =>
    api.get(`/analysis/reports/${id}`, { params: version ? { version } : {} }).then(r => r.data)
export const createAnalysisReport = (value: { name: string; kind: AnalysisReportKind; note: string; job_id: string }): Promise<AnalysisReport> =>
    api.post('/analysis/reports', value).then(r => r.data)
export const addAnalysisReportVersion = (id: string, value: { job_id: string; note: string }): Promise<AnalysisReport> =>
    api.post(`/analysis/reports/${id}/versions`, value).then(r => r.data)
export const updateAnalysisReport = (id: string, value: Partial<{ name: string; kind: AnalysisReportKind; note: string }>): Promise<AnalysisReport> =>
    api.put(`/analysis/reports/${id}`, value).then(r => r.data)
export const deleteAnalysisReport = (id: string) => api.delete(`/analysis/reports/${id}`)

/** Per run: can this page analyse it (SIS3316 runs are HDF5, which RUReader does not convert). */
export interface AnalysisRunFormat { format: 'caendat' | 'hdf5' | 'mixed' | 'listmode' | 'coincidences' | null; converted: boolean; analysable: boolean; reason: string | null }
export const getAnalysisRunFormats = (): Promise<{ runs: Record<string, AnalysisRunFormat> }> => api.get('/analysis/runs').then(r => r.data)
export const queryAnalysisRuns = (params: Record<string, string>): Promise<{runs: number[]}> => api.post('/analysis/query', params).then(r => r.data)


// ── The logbook's own entries ────────────────────────────────────────────────
// Notes, problems, hardware changes: what a shift writes between and about
// its runs, and the one timeline that shows them with the runs
// (server/app/routes/logbook.py; the types are in lib/logbook.ts).

export const getLogbookTypes = () =>
    api.get('/logbook/types').then(res => res.data as LogbookSettings);

/** Replace the entry types, the attachment limit, or both (experiment administrators). */
export const setLogbookTypes = (change: { types?: Partial<LogbookType>[]; max_attachment_mb?: number }) =>
    api.put('/logbook/types', change).then(res => res.data as LogbookSettings);

export const getLogbookTimeline = (query: Record<string, string> = {}, before?: string | null, limit = 50) =>
    api.get('/logbook/timeline', { params: { ...query, limit, ...(before ? { before } : {}) } })
        .then(res => res.data as TimelinePage);

export const getOpenLogEntries = () =>
    api.get('/logbook/open').then(res => (res.data as { entries: LogEntry[] }).entries);

export const getLogbookFacets = () =>
    api.get('/logbook/facets').then(res => res.data as { authors: string[]; tags: string[] });

/** One entry with the text before each edit (`revisions`) and its thread. */
export const getLogEntry = (id: string) =>
    api.get(`/logbook/entries/${encodeURIComponent(id)}`).then(res => res.data as LogEntry);

export interface LogEntryDraft {
    type?: string;
    subject?: string;
    text?: string;
    run_number?: number | null;
    reply_to?: string;
    tags?: string[];
    signed?: string;
}

// A Markdown table of runs for an entry: runs "12, 15-18", or the latest run.
export type RunTable = { markdown: string; runs: number[]; missing: number[] }
export const getRunSummary = (runs?: string) =>
    api.get('/logbook/run_summary', { params: runs ? { runs } : {} }).then(res => res.data as RunTable);
export const createLogEntry = (entry: LogEntryDraft) =>
    api.post('/logbook/entries', entry).then(res => res.data as LogEntry);

export const updateLogEntry = (id: string, change: Omit<LogEntryDraft, 'reply_to' | 'signed'>) =>
    api.put(`/logbook/entries/${encodeURIComponent(id)}`, change).then(res => res.data as LogEntry);

export const deleteLogEntry = (id: string) =>
    api.delete(`/logbook/entries/${encodeURIComponent(id)}`).then(res => res.data as { message: string });

export const resolveLogEntry = (id: string, resolved: boolean) =>
    api.post(`/logbook/entries/${encodeURIComponent(id)}/resolve`, { resolved }).then(res => res.data as LogEntry);

/** Attach files to an entry. `problems` names the ones the server did not keep. */
export const addLogAttachments = (id: string, files: File[]) => {
    const form = new FormData();
    files.forEach((file) => form.append('file', file, file.name));
    return api.post(`/logbook/entries/${encodeURIComponent(id)}/attachments`, form)
        .then(res => res.data as LogEntry & { stored: string[]; problems?: string[] });
};

const logAttachmentUrl = (id: string, name: string) =>
    `/logbook/entries/${encodeURIComponent(id)}/attachments/${encodeURIComponent(name)}`;

export const getLogAttachment = (id: string, name: string) =>
    api.get(logAttachmentUrl(id, name), { responseType: 'blob' }).then(res => res.data as Blob);

export const deleteLogAttachment = (id: string, name: string) =>
    api.delete(logAttachmentUrl(id, name)).then(res => res.data as LogEntry);

/** The logbook as a file: text to read, JSON for a program, or a zip with both and the attachments. */
export const exportLogbook = (format: 'text' | 'json' | 'zip', range: { from?: string; to?: string } = {}) =>
    api.get('/logbook/export', { params: { format, ...range }, responseType: 'blob' })
        .then(res => res.data as Blob);

/** Copy an entry to the group's ELOG server (where that module is on). */
export const postLogEntryToElog = (id: string) =>
    api.post(`/logbook/entries/${encodeURIComponent(id)}/elog`).then(res => res.data as LogEntry & { message: string });

// ── Getting data out: exports, the run table, deposits ───────────────────────
// (server/app/routes/exports.py, deposits.py; the types are in lib/export.ts)

export const getExportOptions = () =>
    api.get('/exports/options').then(res => res.data as ExportOptions);

/** How large an export of these runs would be, by kind of content. Writes nothing. */
export const estimateExport = (selection: ExportSelection, location?: string | null) =>
    api.post('/exports/estimate', { selection, contents: null, location: location || null })
        .then(res => res.data as ExportEstimate);

export const getExports = () =>
    api.get('/exports').then(res => res.data as { exports: ExportJob[]; folder: string; keep_days: number });

export const getExport = (id: string) =>
    api.get(`/exports/${encodeURIComponent(id)}`).then(res => (res.data as { export: ExportJob }).export);

export const createExport = (body: {
    selection: ExportSelection; contents: string[]; format: ExportFormat; compress: boolean; location?: string | null;
}) => api.post('/exports', body).then(res => (res.data as { export: ExportJob }).export);

export const cancelExport = (id: string) =>
    api.post(`/exports/${encodeURIComponent(id)}/cancel`).then(res => (res.data as { export: ExportJob }).export);

export const verifyExport = (id: string) =>
    api.post(`/exports/${encodeURIComponent(id)}/verify`).then(res => (res.data as { export: ExportJob }).export);

export const deleteExport = (id: string) =>
    api.delete(`/exports/${encodeURIComponent(id)}`).then(res => res.data as { exports: ExportJob[] });

export const downloadExport = (id: string, part?: string) =>
    api.get(`/exports/${encodeURIComponent(id)}/download`, { params: part ? { part } : {}, responseType: 'blob' })
        .then(res => res.data as Blob);

export const setExportKeepDays = (keepDays: number) =>
    api.put('/exports/settings', { keep_days: keepDays }).then(res => res.data as { keep_days: number });

/** The run table as a file (runs.csv or runs.json), of these runs or of all. */
export const downloadRunTable = (format: 'csv' | 'json', runs?: number[]) =>
    api.get('/exports/run-table', { params: { format, ...(runs?.length ? { runs: runs.join(',') } : {}) }, responseType: 'blob' })
        .then(res => res.data as Blob);

export const getCitation = (run?: number) =>
    api.get('/exports/citation', { params: run === undefined ? {} : { run } })
        .then(res => res.data as { citation: string | null; doi: string | null; identifier: string | null });

/** The address of this server, for a command a person copies. */
export const apiAddress = () => (api.defaults.baseURL || (typeof window !== 'undefined' ? window.location.origin : '')).replace(/\/$/, '');

export const getRepository = () =>
    api.get('/repository').then(res => res.data as RepositorySettings);

export const setRepository = (change: Partial<{
    base_url: string; token: string; community: string; default_license: string; test: boolean;
}>) => api.put('/repository', change).then(res => res.data as RepositorySettings);

export const testRepository = () =>
    api.post('/repository/test').then(res => res.data as { ok: boolean; message: string; base_url: string });

export const getDeposits = () =>
    api.get('/deposits').then(res => (res.data as { deposits: Deposit[] }).deposits);

export const getRunDeposits = (run: number) =>
    api.get('/deposits', { params: { run } }).then(res => (res.data as { deposits: RunDeposit[] }).deposits);

export const prefillDeposit = (selection: ExportSelection, contents: string[], versionOf?: string | null) =>
    api.post('/deposits/prefill', { selection, contents, version_of: versionOf || null })
        .then(res => res.data as DepositPrefill);

export const createDeposit = (body: {
    selection: ExportSelection; contents: string[]; form: DepositForm; version_of?: string | null;
}) => api.post('/deposits', body).then(res => (res.data as { deposit: Deposit }).deposit);

const depositAction = (id: string, action: string, body?: object) =>
    api.post(`/deposits/${encodeURIComponent(id)}/${action}`, body ?? {})
        .then(res => (res.data as { deposit: Deposit }).deposit);

export const resumeDeposit = (id: string) => depositAction(id, 'resume');
export const stopDeposit = (id: string) => depositAction(id, 'stop');
export const refreshDeposit = (id: string) => depositAction(id, 'refresh');
export const discardDeposit = (id: string) => depositAction(id, 'discard');
/** Publish the draft. Cannot be undone: only after the person has been told so. */
export const publishDeposit = (id: string) => depositAction(id, 'publish', { confirm: 'publish' });

export const removeDeposit = (id: string) =>
    api.delete(`/deposits/${encodeURIComponent(id)}`).then(res => (res.data as { deposits: Deposit[] }).deposits);

// ── Slow control (server/app/routes/slow_control.py) ─────────────────────────
// Gauges and pumps on serial ports: found, added, read and commanded.

export type SlowReadingStatus = 'ok' | 'off' | 'underrange' | 'overrange' | 'error' | 'no_sensor';

export interface SlowReading {
    id: string;
    label: string;
    unit: string;
    kind: 'pressure' | 'speed' | 'temperature' | 'power' | 'state' | 'current' | 'hours' | string;
    value: number | string | null;
    status: SlowReadingStatus;
    text?: string;
    at?: number | string | null;
    graphite?: boolean;
    stats?: boolean;
    default_label?: string;
    /** The name it is stored under (Graphite, stats.csv, alert rules). */
    metric?: string;
}

export interface SlowActionParam { id: string; label: string; unit?: string; min?: number; max?: number }

export interface SlowAction {
    id: string;
    label: string;
    /** What the driver says about it ("the backing pump must be running"). */
    description?: string;
    confirm?: boolean;
    danger?: boolean;
    params?: SlowActionParam[];
}

export interface SlowDevice {
    id: string;
    label: string;
    driver: string;
    driver_label?: string;
    model?: string;
    kind: 'gauge' | 'pump' | string;
    port: string;
    address?: number | null;
    enabled: boolean;
    poll_s: number;
    connected?: boolean;
    last_ok?: number | string | null;
    error?: string | null;
    state: 'ok' | 'stale' | 'error' | 'off' | string;
    readings: SlowReading[];
    actions: SlowAction[];
    /** What the device said when it was added: model, firmware, channels. */
    info?: { model?: string; firmware?: string; channels?: number; [key: string]: unknown };
    /** The last command sent: by whom, when (epoch s), and how it went. */
    last_action?: { action: string; label: string; by: string; at: number; ok: boolean; message?: string } | null;
}

export interface SlowDriver {
    key: string;
    label: string;
    kind: 'gauge' | 'pump' | string;
    description?: string;
    /** RS-485 or pump-number address, where the device has one. */
    address?: { default: number; min: number; max: number } | null;
    serial_defaults?: { baudrate?: number; [key: string]: unknown };
    readings_template?: { id: string; label: string; unit: string; kind: string }[];
    actions?: SlowAction[];
    /** Which manual the protocol comes from (or that it is still to be checked). */
    source?: string;
}

export interface SlowPort { port: string; description?: string; hwid?: string; in_use_by?: string | null; simulated?: boolean }

export interface SlowDiscovery {
    state: 'idle' | 'running' | 'done' | 'failed' | string;
    found: { port: string; driver: string; driver_label?: string; model?: string; channels?: number; address?: number | null }[];
    tried?: number;
    total?: number;
    message?: string;
}

export interface SlowDeviceSettings {
    label?: string;
    enabled?: boolean;
    poll_s?: number;
    readings?: Record<string, { label?: string; graphite?: boolean; stats?: boolean }>;
}

export const getSlowDrivers = () =>
    api.get('/slow_control/drivers').then(res => res.data as SlowDriver[]);

export const getSlowPorts = (simulated = false) =>
    api.get('/slow_control/ports', { params: simulated ? { simulated: 1 } : {} }).then(res => res.data as SlowPort[]);

export const startSlowDiscovery = (body: { ports?: string[]; drivers?: string[] } = {}) =>
    api.post('/slow_control/discover', body).then(res => res.data as SlowDiscovery);

export const getSlowDiscovery = () =>
    api.get('/slow_control/discover').then(res => res.data as SlowDiscovery);

export const getSlowDevices = () =>
    api.get('/slow_control/devices').then(res => res.data as SlowDevice[]);

/** `force`: add it although nothing answered on the port (409 code "no_answer"). */
export const addSlowDevice = (body: { label: string; driver: string; port: string; address?: number | null; serial?: Record<string, unknown>; poll_s?: number; force?: boolean }) =>
    api.post('/slow_control/devices', body).then(res => res.data as SlowDevice);

export const updateSlowDevice = (id: string, body: SlowDeviceSettings) =>
    api.put(`/slow_control/devices/${encodeURIComponent(id)}`, body).then(res => res.data as SlowDevice);

/** The alert rules watching a device's readings: asked before removing it. */
export const getSlowDeviceRules = (id: string) =>
    api.get(`/slow_control/devices/${encodeURIComponent(id)}/rules`).then(res => (res.data?.rules ?? []) as string[]);

/** `force`: also when alert rules watch it (the server asks first: 409 used_by_rules). */
export const removeSlowDevice = (id: string, force = false) =>
    api.delete(`/slow_control/devices/${encodeURIComponent(id)}${force ? '?force=1' : ''}`).then(res => res.data);

/** `confirm`: the device's label as typed, which the server asks for a dangerous command. */
export const slowDeviceAction = (id: string, action: string, params?: Record<string, number>, confirm?: string) =>
    api.post(`/slow_control/devices/${encodeURIComponent(id)}/actions/${encodeURIComponent(action)}`,
             { ...(params ? { params } : {}), ...(confirm !== undefined ? { confirm } : {}) })
        .then(res => res.data as { ok: boolean; message?: string });

/** Every numeric slow-control reading, by the name it is stored under: for stats.csv and alert rules. */
export interface SlowMetric { metric: string; device: string; device_label: string; reading: string; label: string; unit: string; kind: string; stored: boolean }

export const getSlowMetrics = () =>
    api.get('/slow_control/metrics').then(res => res.data as SlowMetric[]);

export const getSlowHistory = (device: string, reading: string, minutes = 60) =>
    api.get('/slow_control/history', { params: { device, reading, minutes } }).then(res => res.data as { t: number; v: number }[]);
