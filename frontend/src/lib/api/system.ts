// The installation: site settings, updates, plug-ins, demo mode, the setup guide, the System page.
import { noteRestartAsked } from '@/store/server-link-store';
import type { BundlePlan, DatabaseCheck, DiagnosticReport, DiagnosticSummary } from '@/lib/diagnostics';
import api from './client';
import type { RunField } from './runs';

// Small view preferences kept by the server for everyone (the waveform and PSD
// channel selections, the trace chosen per board): GET /api/cache, POST to save.
// Through the API client, with the login: a bare fetch was refused (401).
export type ViewCacheType = 'visualization-channels' | 'wave-config'
export const readViewCache = <T = Record<string, unknown>>(type: ViewCacheType): Promise<T | null> =>
    api.get('/api/cache', { params: { type } }).then(res => (res.data?.success ? res.data.data as T : null));
export const writeViewCache = (type: ViewCacheType, data: Record<string, unknown>) =>
    api.post('/api/cache', { type, data }).then(res => res.data);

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
    /** The mark next to the name where there is no logo, and the ones offered. */
    symbol: string;
    symbols: string[];
    /** 'browser', 'UTC' or a zone such as Europe/Rome. */
    time_zone: string;
    date_format: 'browser' | 'iso' | 'dmy' | 'mdy';
}

export const getSiteSettings = () =>
    api.get('/site/settings').then(res => res.data as SiteSettings);

export const setSiteSettings = (change: { name?: string; modules?: Record<string, boolean>;
                                         update_check?: boolean; update_repository?: string;
                                         organisation?: string; accent?: string; symbol?: string;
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
// Warnings each person has hidden for a while (server/app/services/snoozes.py):
// key → until (Unix seconds).
export const getSnoozes = () =>
    api.get('/me/snoozes').then(res => res.data as { hidden: Record<string, number>; choices_min: number[] });
export const setSnooze = (key: string, minutes: number) =>
    api.put(`/me/snoozes/${encodeURIComponent(key)}`, { minutes }).then(res => res.data.hidden as Record<string, number>);
export const clearSnooze = (key: string) =>
    api.delete(`/me/snoozes/${encodeURIComponent(key)}`).then(res => res.data.hidden as Record<string, number>);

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

// Plug-in files of the installation (its administrators only): the Python
// files that add a digitizer driver ('daq'), a current module ('current') or a
// slow-control driver ('slow_control').
export type PluginKind = 'daq' | 'current' | 'slow_control';
export interface PluginFile {
    name: string;
    size: number;
    /** Unix seconds. */
    modified: number;
    /** Something of it can be used. False with no errors: installed since the server last looked. */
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
