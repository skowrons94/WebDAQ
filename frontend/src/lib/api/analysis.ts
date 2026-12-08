// Offline analysis.
import api from './client';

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
