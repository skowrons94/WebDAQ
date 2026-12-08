// Getting data out: exports, the run table, deposits.
import type {
    Deposit, DepositForm, DepositPrefill, ExportEstimate, ExportFormat, ExportJob, ExportOptions,
    ExportSelection, RepositorySettings,
} from '@/lib/export';
import api from './client';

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

export const getRepository = () =>
    api.get('/repository').then(res => res.data as RepositorySettings);

export const setRepository = (change: Partial<{
    base_url: string; token: string; community: string; default_license: string; test: boolean;
}>) => api.put('/repository', change).then(res => res.data as RepositorySettings);

export const testRepository = () =>
    api.post('/repository/test').then(res => res.data as { ok: boolean; message: string; base_url: string });

export const getDeposits = () =>
    api.get('/deposits').then(res => (res.data as { deposits: Deposit[] }).deposits);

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
