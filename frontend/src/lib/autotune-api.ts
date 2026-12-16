import api from '@/lib/api'
import type {TunerControls} from '@/lib/tuner-controls'

export interface TunerParameter { id: string; name: string; group: string; unit: string; factor?: number; choices?: number[]; description: string; effect: string; current: number; low: number; high: number }
export interface TunerBoard { id: string; name: string; dpp: string; chan: string | number; link_type: string; link_num: string; enabled_channels?: number[]; tuner_supported?: boolean; connection: { connected?: boolean; ready?: boolean; failed?: boolean } }
export interface TunerQueueEntry { board: string; channel: number; cycle: number; status: string; session?: string; reason?: string; retained?: boolean; fit?: { resolution_pct?: number } }
export interface TunerQueue { targets?: {board: string; channel: number; kind: string}[]; repeat?: number; status: string; batch_session: string; total: number; current: number; entries: TunerQueueEntry[]; report?: string }
export interface TunerJob { id: string; status: string; active: boolean; session?: string; kind: string; log: string; created_at: number; queue?: TunerQueue }
export interface TunerStatus { freeze_job?: {active:boolean;status:string;stage?:string;error?:string}; last_controls?: TunerControls; selected_target?: {board: string; channel: number}; available: boolean; reason?: string; api_url?: string; running: boolean; physical: boolean; boards: TunerBoard[]; parameters?: TunerParameter[]; parameter_error?: string; job?: TunerJob; external_busy?: boolean; reconnecting?: boolean; usb_nodes?: string[]; target?: { center: number; roi: number[]; tolerance: number } }
export interface TunerSession { target?: {board: string; channel: number}; id: string; kind: string; complete: boolean; retained?: boolean; pending: boolean; failed: boolean; count?: number; report?: string }
export interface TunerRow { shape_image?: string; shape_score?: number; shape_penalty?: number; tilt?: number; undershoot?: number; shape_valid?: boolean; index: number; label: string; phase: string; valid: boolean; params: Record<string, number | null>; registers: Record<string, number>; resolution?: number | null; resolution_error?: number | null; centroid?: number | null; fwhm?: number | null; net?: number | null; score?: number | null; pileup?: number | null; rms?: number | null; overshoot?: number | null; tail?: number | null; elapsed?: number; target_reached?: boolean; warning?: string; tracking?: string; image?: string; timing_image?: string; roi?: number[] }
export interface TunerSensitivity { metric: string; note: string; margin: number; valid_measurements: number; prior_source?: string; parameters: {id: string; name: string; status: string; priority: number; pairs: number; significant_pairs: number; tested_range?: number[]; coverage: number; effect?: number; error?: number; prior_status?: string; prior_source?: string}[] }
export interface TunerDetail { auto_roi?: {center: number; roi: number[]; preview_seconds: number}; sensitivity?: TunerSensitivity; target?: {board: string; channel: number}; batch?: TunerQueue; id: string; rows: TunerRow[]; initial: Record<string, number>; live: { label?: string; phase?: string; elapsed_s?: number; fit_center?: number; fit?: { centroid?: number; resolution_pct?: number; net?: number }; target_net?: number }; summary: { complete?: boolean; retained?: boolean; improvement_confirmed?: boolean; energy_improvement_confirmed?: boolean; shape_improvement_confirmed?: boolean; applied?: Record<string, number>; reason?: string }; failure: { message?: string; error?: string }; report?: string }
export interface TunerPlot { spectrum: { x: number; y: number }[]; roi: { x: number; y: number }[]; waveform: { x: number; y: number }[]; row: TunerRow }
export interface LiveTunerFit { available: boolean; updated_at?: number; age_s?: number; reason?: string; live: {label?: string;phase?: string; elapsed_s?: number;net?: number;target_net?: number;fit_accepted?: boolean;quality?: {event_rate?: number}}; fit?: {centroid: number; fwhm: number; resolution_pct: number; resolution_err_pct: number;chi2ndf: number; warning?: string;net?: number}; bounds?: number[]; spectrum: {x:number;y:number}[];roi: {x:number;y:number;model?:number;background?:number;residual?:number}[] }
export interface TunerCheckpoint {id:string;board:string;channel:number;completed_trials:number;remaining_trials:number;created_at:string}
export const tunerApi = {
 checkpoints:()=>api.get<TunerCheckpoint[]>('/autotune/checkpoints').then(r=>r.data),
 freeze:()=>api.post('/autotune/freeze').then(r=>r.data),
 resume:(name:string)=>api.post(`/autotune/resume/${encodeURIComponent(name)}`).then(r=>r.data),
  liveFit: (name:string)=>api.get<LiveTunerFit>(`/autotune/sessions/${encodeURIComponent(name)}/live-plot`).then(r=>r.data),
  status: (board = '0', channel = 1) => api.get<TunerStatus>('/autotune/status', {params: {board, channel}}).then(r => r.data),
  sensitivity: (name: string) => api.get<TunerSensitivity>(`/autotune/sessions/${encodeURIComponent(name)}/files/sensitivity.json`).then(r => r.data),
  sessions: () => api.get<TunerSession[]>('/autotune/sessions').then(r => r.data),
  session: (name: string) => api.get<TunerDetail>(`/autotune/sessions/${encodeURIComponent(name)}`).then(r => r.data),
  plot: (name: string, index: number) => api.get<TunerPlot>(`/autotune/sessions/${encodeURIComponent(name)}/plot/${index}`).then(r => r.data),
  start: (config: unknown) => api.post('/autotune/start', config).then(r => r.data),
  stop: () => api.post('/autotune/stop').then(r => r.data),
  reconnect: () => api.post('/autotune/reconnect').then(r => r.data),
  file: (name: string, file: string) => api.get(`/autotune/sessions/${encodeURIComponent(name)}/files/${file.split('/').map(encodeURIComponent).join('/')}`, { responseType: 'blob', timeout: 120000 }).then(r => r.data as Blob),
}
