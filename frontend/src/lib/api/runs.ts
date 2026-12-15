// Runs: start and stop, run parameters, run records and run files.
import type { RunDeposit } from '@/lib/export';
import type { CaenBoardInfo, SoftwareVersions } from './boards';
import api, { live } from './client';

/** `overwrite`: the person confirmed replacing a run that already exists. */
export const startRun = (options?: { overwrite?: boolean }) =>
    api.post('/experiment/start_run', options?.overwrite ? { overwrite: true } : undefined);

export const stopRun = () => 
    api.post('/experiment/stop_run');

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

/** Record the DOI a repository gave a run; '' takes it away. */
export const setRunDoi = (runNumber: number, doi: string) =>
    api.post('/experiment/add_run_metadata', { run_number: runNumber, doi });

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

/** path: ROOT files only, the full path (they can be in the ROOT folder of the conversion settings). */
export interface RunFileEntry { name: string; bytes: number; path?: string }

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

/** Kept on the server for everyone: where ROOT files go ("" = the run directory) and the timestamp unit. */
export interface ConversionSettings { root_dir: string; ts_unit: string }

export const getConversionSettings = (): Promise<ConversionSettings> =>
    api.get('/data/conversion/settings').then(res => res.data);

export const saveConversionSettings = (changes: Partial<ConversionSettings>): Promise<ConversionSettings> =>
    api.put('/data/conversion/settings', changes).then(res => res.data);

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

export const setRunNumber = (value: number) =>
    api.post('/experiment/set_run_number', { value: value });

export const checkRunDirectoryExists = ( ) => 
    api.get(`/experiment/check_run_directory`).then(res => res.data);

export const getRunStatus = () =>
    live.get('/experiment/get_run_status').then(r => r.data as any);

export const getStartTime = () => 
    live.get('/experiment/get_start_time').then(r => r.data as any);

// Auto-restart on board failure
export const getAutoRestart = () =>
    api.get('/experiment/get_auto_restart').then(res => res.data);

export const setAutoRestart = (enabled: boolean, delay?: number) =>
    api.post('/experiment/set_auto_restart', { enabled, delay });

/** The first run number from the current one on with no record and no run files. */
export const getNextFreeRun = () =>
    api.get('/experiment/next_free_run').then(res => Number(res.data?.run));
