// Spectra and traces, coincidences and the energy calibration.
import type { LiveResult } from '@/lib/live';
import api, { live, spectrum } from './client';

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
export const getPsd = (boardId: string, channel: string) =>
    live.get(`/psd/${boardId}/${channel}`, {}, spectrum).then(r => r.data as any);
// Per-board waveform control
export const activateWaveformBoard = (boardId: string) =>
    api.post(`/waveforms/activate/${boardId}`).then(res => res.data);
export const deactivateWaveformBoard = (boardId: string) =>
    api.post(`/waveforms/deactivate/${boardId}`).then(res => res.data);
export const getWaveformStatusPerBoard = (): Promise<{ [boardId: string]: boolean }> =>
    live.get('/waveforms/status_per_board').then(r => r.data as any);
// Calibration
export const getCalib = (boardName: string, boardId: string, channel: string) =>
    api.get(`/calib/get/${boardName}/${boardId}/${channel}`);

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
// The spectrum of a Histograms card of a gate, with its change flag.
export const getCoincLive = (gateId: string, sum: boolean, boardId: string, channel: number): Promise<LiveResult<any>> =>
    live.get(sum ? `/coincidences/${gateId}/sum` : `/coincidences/${gateId}/spectrum/${boardId}/${channel}`, {}, spectrum);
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
