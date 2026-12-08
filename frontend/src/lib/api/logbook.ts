// The logbook's entries and the PSI ELOG.
import type { LogEntry, LogbookSettings, LogbookType, TimelinePage } from '@/lib/logbook';
import api from './client';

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

export const getElogEntries = (params: { limit?: number; offset?: number; search?: string } = {}) =>
    api.get('/elog/entries', { params }).then(res => res.data as ElogEntryList);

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
