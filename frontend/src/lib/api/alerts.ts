// Notification transports, alert rules and alert events.
import api from './client';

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
    type: 'board_failure' | 'run_problem' | 'stalled_buffers' | 'beam_current' | 'graphite_metric' | 'measurement';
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
