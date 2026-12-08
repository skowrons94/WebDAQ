// Metrics: stats paths, monitoring servers, rates.
import {
    seriesRoute, type MetricBackend, type MetricConnection, type Retention, type RetentionLimits,
} from '@/lib/metric-store';
import api, { live } from './client';

// The series of one metric, for a dashboard card. `entityName` is a metric
// path ("lab.vacuum.pressure"), read through the generic route; the fixed
// names of older cards ("terminal_voltage") are read as the path they stood for (seriesRoute).
export const getMetricData = (entityName: string, from: string = '-10s', until: string = 'now') =>
    api.get(seriesRoute(entityName), { params: { from, until } }).then(res => res.data);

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

export const stopStatsRun = () =>
    api.post('/stats/run/stop').then(res => res.data);

export const getStatsRunStatus = () =>
    live.get('/stats/run/status').then(r => r.data as any);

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
    /** Another program holds the port. */
    in_use?: boolean;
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
