// Beam current: the current modules and monitors.
import type { MetricBackend } from '@/lib/metric-store';
import api, { live } from './client';

// Current reading APIs
export const stopAcquisitionCurrent = () =>
    api.post('/current/stop');
export const resetDeviceCurrent = () =>
    api.post('/current/reset');
export const getDataCurrent = () =>
    live.get('/current/data').then(r => r.data as any);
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

/** The beam current at the start of the running run ({current: null} when not known). */
export const getRunStartCurrent = () =>
    api.get('/current/run_start').then(res => res.data as { current: number | null; source: string | null });
