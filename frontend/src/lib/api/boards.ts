// Boards: the board list, drivers, settings and registers, discovery, health.
import api, { live } from './client';
import type { CurrentModuleField } from './current';

// Functions for board management
export const getBoardConfiguration = () =>
    api.get('/experiment/get_board_configuration');

export const addBoard = (boardData: any) =>
    api.post('/experiment/add_board', boardData);

export const removeBoard = (boardId: string) =>
    api.post('/experiment/remove_board', { id: boardId });

/** Reset board: its connection reopened; a CAEN board also gets a software reset. Not during a run. */
export const resetBoard = (boardId: string) =>
    api.post('/experiment/reset_board', { id: boardId });

/** The boards rebuilt from their register files after a damaged settings file were checked. */
export const confirmBoards = () =>
    api.post('/experiment/confirm_boards').then(res => res.data as { confirmed: number });

// ── Digitizer drivers ────────────────────────────────────────────────────────
// Every board belongs to a driver (server/app/boards/drivers): the built-in
// ones (CAEN, SIS3316, the simulated board of demo mode) or one a laboratory
// added as a plug-in file. A driver without pages of its own is "generic":
// its forms are drawn from the schemas it declares. See lib/daq-drivers.ts.
/** A setting as a driver declares it; `group` is the heading it is drawn under. */
export type DaqField = CurrentModuleField & { group?: string };
export type DaqValues = Record<string, number | string | boolean>;
export interface DaqCapabilities {
    energy_spectra: boolean;
    psd: boolean;
    time_between_hits: boolean;
    waveforms: boolean;
    /** Recording waveforms can be switched on and off for a board. */
    waveform_switch: boolean;
    list_mode_files: boolean;
    rates: boolean;
    timestamps: boolean;
    /** Settings may be changed while a run is going. */
    online_settings: boolean;
    scan: boolean;
    free_running: boolean;
    synchronisation: boolean;
    simulated: boolean;
    variants: string[];
}
export interface DaqDataFormat {
    name: string;
    pattern: string;
    media_type: string;
    description: string;
    documentation: string;
    reader: string;
}
export interface DaqDriver {
    key: string;
    label: string;
    description: string;
    version: string;
    builtin: boolean;
    /** "built in", or the plug-in file it came from. */
    source: string;
    /** False for a plug-in that could not be loaded; `error` says why. */
    available: boolean;
    error: string | null;
    /** May be chosen in "add a board" in the experiment's present mode. */
    offered: boolean;
    // The rest only for a driver that is available.
    capabilities?: DaqCapabilities;
    connection_schema?: DaqField[];
    board_schema?: DaqField[];
    channel_schema?: DaqField[];
    data_formats?: DaqDataFormat[];
    /** Hand-written pages: 'caen-registers', 'tuner', 'sis3316'. */
    pages?: string[];
    /** No hand-written pages: everything is drawn from the schemas. */
    generic?: boolean;
    max_board_id?: number;
    demo_only?: boolean;
}
export interface DaqDriverList {
    drivers: DaqDriver[];
    plugins_dir: string;
    demo: boolean;
}
/** A configured board with what its driver offers, as /daq/boards lists it. */
export interface DaqBoard {
    id: string | number;
    name?: string;
    chan?: number | string;
    dpp?: string;
    link_type?: string;
    link_num?: string | number;
    vme?: string;
    vendor?: string;
    simulated?: boolean;
    connection?: DaqValues;
    serial?: string | number | null;
    firmware?: string | null;
    driver: string;
    driver_label: string;
    driver_version: string;
    driver_available: boolean;
    driver_error: string | null;
    pages: string[];
    generic: boolean;
    capabilities: DaqCapabilities | null;
}
export interface DaqBoardList {
    boards: DaqBoard[];
    /** Said on the run page when boards of different drivers share no clock. */
    mixed_drivers_notice: string | null;
    /** Why a run would be refused as far as the drivers go. */
    problem: string | null;
}
export interface DaqScanResult {
    label: string;
    connection: DaqValues;
    model?: string | null;
    serial?: string | number | null;
    channels?: number | null;
}
export interface DaqProbeResult {
    model?: string | null;
    serial?: string | number | null;
    firmware?: string | null;
    channels?: number | null;
}
export interface DaqBoardSettings {
    board: DaqBoard;
    board_schema: DaqField[];
    channel_schema: DaqField[];
    settings: { board: DaqValues; channels: DaqValues[] };
    running: boolean;
    /** The driver takes new settings during a run. */
    online: boolean;
    data_formats: DaqDataFormat[];
}
export interface DaqSettingsChange {
    board?: DaqValues;
    /** By channel number. */
    channels?: Record<string, DaqValues>;
}
export const getDaqDrivers = () =>
    api.get('/daq/drivers').then(res => res.data as DaqDriverList);
export const scanDaqDriver = (key: string) =>
    api.post(`/daq/drivers/${encodeURIComponent(key)}/scan`).then(res => res.data as { found: DaqScanResult[] });
export const probeDaqDriver = (key: string, connection: DaqValues) =>
    api.post(`/daq/drivers/${encodeURIComponent(key)}/probe`, { connection }).then(res => res.data as DaqProbeResult);
export const getDaqBoards = () =>
    api.get('/daq/boards').then(res => res.data as DaqBoardList);
/** The board list with each board's driver, in the shape getBoardConfiguration
 *  answers ({ data }), so a page changes one name. The plain list when the
 *  driver routes cannot be read; lib/daq-drivers.ts then reads the old fields. */
export const getBoardsWithDrivers = (): Promise<{ data: DaqBoard[] }> =>
    getDaqBoards().then(res => ({ data: res.boards })).catch(() => getBoardConfiguration());
export const getDaqBoardSettings = (boardId: string | number) =>
    api.get(`/daq/boards/${encodeURIComponent(String(boardId))}/settings`).then(res => res.data as DaqBoardSettings);
export const updateDaqBoardSettings = (boardId: string | number, change: DaqSettingsChange) =>
    api.put(`/daq/boards/${encodeURIComponent(String(boardId))}/settings`, change)
        .then(res => res.data as DaqBoardSettings & { applied: boolean; message: string });

// ── Struck SIS3316 (Ethernet) ────────────────────────────────────────────────
// A board dict with vendor 'sis3316' carries its IP address in link_num. Its
// settings are sis3316daq's model (board / channel_defaults / sparse channels),
// not CAEN registers; see server/native/sis3316daq/sis3316daq/settings.py.
export type Sis3316ChannelSettings = {
    enabled: boolean;
    invert: boolean;
    input_range: string;
    termination_50ohm: boolean;
    dac_offset: number;
    internal_trigger: boolean;
    external_trigger: boolean;
    trigger_peaking: number;
    trigger_gap: number;
    trigger_threshold: number;
    high_energy_threshold: number;
    cfd: 'off' | 'zero' | '50';
    trigger_pulse_length: number;
    energy_peaking: number;
    energy_gap: number;
    tau_table: number;
    tau_factor: number;
    energy_extra_filter: number;
    energy_pickup_index: number;
    histogram_divider: number;
    histogram_offset: number;
    histogram_pileup: boolean;
};

export type Sis3316BoardSettings = {
    sample_clock_mhz: number;
    header_id: number;
    readout_interval_ms: number;
    bank_threshold_words: number;
    trigger_gate_window: number;
    pre_trigger_delay: number;
    raw_samples: number;
    raw_start_index: number;
    pileup_window: number;
    repileup_window: number;
    save_peak_accumulators: boolean;
    save_maw_values: boolean;
    maw_test_buffer_length: number;
    maw_test_buffer_pretrigger: number;
    maw_test_buffer_energy: boolean;
    onboard_histograms: boolean;
    nim_ti_as_trigger: boolean;
    nim_ti_timestamp_clear: boolean;
    lemo_co_select: number;
    lemo_to_select: number;
    lemo_uo_select: number;
    spectrum_bins: number;
    [key: string]: number | boolean | string;
};

export type Sis3316Settings = {
    board: Sis3316BoardSettings;
    channel_defaults: Sis3316ChannelSettings;
    channels: Record<string, Partial<Sis3316ChannelSettings>>;
};

export type Sis3316SettingsResponse = {
    settings: Sis3316Settings;
    defaults: Sis3316Settings;
    clock_choices: number[];
    input_ranges: string[];
    running: boolean;
};

export type Sis3316Info = {
    model: string;
    serial: number;
    mac: string;
    vme_fpga_firmware: string;
    adc_fpga_firmware: string[];
    adc_type: string;
    udp_protocol: string;
    hardware_version: number;
    temperature_c: number;
    sample_clock_mhz?: number;
    host?: string;
    failed?: boolean;
    already_configured?: boolean;
};

export const probeSis3316 = (host: string) =>
    api.post('/sis3316/probe', { host }).then(res => res.data as Sis3316Info);
export const getSis3316Info = (boardId: string) =>
    api.get(`/sis3316/${boardId}/info`).then(res => res.data as Sis3316Info);
export const getSis3316Settings = (boardId: string) =>
    api.get(`/sis3316/${boardId}/settings`).then(res => res.data as Sis3316SettingsResponse);
export const setSis3316Settings = (boardId: string, settings: Sis3316Settings) =>
    api.post(`/sis3316/${boardId}/settings`, { settings })
        .then(res => res.data as { settings: Sis3316Settings; applied: boolean; online?: boolean; warning?: string });
// ROOT JSON of the board's own 64K-bin energy histogram (first `bins` bins)
export const getSis3316OnboardHistogram = (boardId: string, channel: number, bins: number) =>
    api.get(`/sis3316/${boardId}/onboard_histogram/${channel}`, { params: { bins } }).then(res => res.data);
export const clearSis3316OnboardHistograms = (boardId: string, channels?: number[]) =>
    api.post(`/sis3316/${boardId}/onboard_histogram/clear`, { channels });
export const getSis3316Counters = (boardId: string) =>
    api.get(`/sis3316/${boardId}/counters`)
        .then(res => res.data as { names: string[]; channels: Record<string, number>[] });
// ROOT JSON of the last trapezoid (MAW test buffer) trace of a channel
export const getSis3316Maw = (boardId: string, channel: number) =>
    api.get(`/sis3316/${boardId}/maw/${channel}`).then(res => res.data);

// ── Multi-board synchronisation ──────────────────────────────────────────────
// There is no separate sync setting: whether a board joins the chain is decided
// by its own Acquisition Control register (0x8100), edited in the CAEN
// dashboard. This endpoint reads those registers back and reports the resulting
// chain. To CHANGE it, write reg_8100 with setSetting().

/** Acquisition Control (0x8100) bits[1:0] — Start/Stop Mode Selection. */
export const START_MODE_SW = 0
export const START_MODE_SIN_GPI = 1
export const START_MODE_FIRST_TRIGGER = 2
export const START_MODE_LVDS = 3

export interface SyncChainEntry {
    board_id: string | number
    name: string
    /** 0x8100[1:0] as configured. */
    start_mode: number
    start_mode_name: string
    /** True when the board waits for an external start (i.e. is in the chain). */
    synchronised: boolean
    /** 0x8100[6]: 0 = internal 50 MHz oscillator, 1 = external CLK-IN. */
    clock_source: number
    /** The whole 0x8100 register, so edits are read-modify-write. */
    acquisition_control: number
    /** 0x811C[17:16]: 0 = Trigger (per 0x8110), 3 = S-IN propagation, ... */
    trg_out_mode: number
    front_panel_io_control: number
    /** 0x8110[31]: software trigger reaches TRG-OUT (the master needs this). */
    sw_trigger_to_trg_out: number
    /** 0x8110[30]: TRG-IN reaches TRG-OUT (needed to forward down the chain). */
    ext_trigger_to_trg_out: number
    trg_out_mask: number
    role: 'master' | 'slave' | 'independent'
    /** Reasons this board's start signal would not propagate; empty when fine. */
    problems: string[]
    /** Position in the chain, master first. Absent for an independent board. */
    chain_position?: number
    /**
     * What this board actually needs for the chain to start — the master makes
     * its own trigger, so it needs no TRG-IN → TRG-OUT, and the last board drives
     * nothing at all.
     */
    needs?: {
        start_mode_first_trigger: boolean
        trg_out_trigger: boolean
        sw_trigger_to_trg_out: boolean
        ext_trigger_to_trg_out: boolean
    }
}

export interface SyncSettings {
    mode: 'daisy-chain' | 'independent'
    chain: SyncChainEntry[]
    synchronised_count: number
    /** False when there is only one board — nothing to chain. */
    applicable: boolean
    /** The register the dashboard edits to change any of this. */
    register: string
    /** The board that fires the software trigger, when there is a chain. */
    master_board_id?: string | number | null
    /**
     * Whether the master was read from the hardware ('board register id') or
     * assumed from the configuration ('configured id') — the latter is a guess,
     * and the two differ when a board's register id is not its link number.
     */
    master_from?: 'board register id' | 'configured id' | 'none'
    /** Boards of different drivers share no clock. */
    mixed_drivers_notice?: string | null
}

export const getSyncSettings = (): Promise<SyncSettings> =>
    api.get('/experiment/get_sync_settings').then(res => res.data);

// ── Board identity / provenance ──────────────────────────────────────────────

export interface CaenBoardInfo {
    board_id: string
    board_index: number
    model_name: string
    model: number
    family_code: number
    form_factor: number
    channels: number
    adc_bits: number
    serial_number: number
    pcb_revision: number
    board_reg_id: number
    dpp_type: string
    dpp_code: number
    ns_per_sample: number
    ns_per_timetag: number
    roc_firmware: string
    amc_firmware: string
    license: string
    channel_enable_mask: number
    acquisition_control: number
    board_configuration: number
    front_panel_io_control: number
    global_trigger_mask: number
    trg_out_enable_mask: number
    run_delay: number
    /** Acquisition Control (0x8100) bits[1:0], as read back from the board. */
    start_mode: number
    start_mode_name: string
    sync_role: 'master' | 'slave' | 'independent'
    conn_type: number
    link_num: number
    node: number
    vme_base: number
    configured_name?: string
    configured_dpp?: string
    link_type?: string
}

export interface SoftwareVersions {
    webdaq: string
    python: string
    platform: string
    caendaq: string | null
    caendaq_has_caen: boolean | null
    acquisition_mode: string
    /** The digitizer drivers of this installation, by key. */
    drivers?: Record<string, { label?: string; version?: string }>
}

export interface BoardInfoResponse {
    /** Each entry also names its driver (driver, driver_label, driver_version). */
    boards: CaenBoardInfo[]
    software: SoftwareVersions
    sync_mode: string
    running: boolean
    mixed_drivers_notice?: string | null
}

/** Live board identity + acquisition registers. `boards` is only populated
 *  while a run is configured (that is when the digitizers are open). */
export const getBoardInfo = (): Promise<BoardInfoResponse> =>
    api.get('/experiment/board_info').then(res => res.data);
// Acquisition file write bandwidth (MB/s), from caendaq statistics
export const getFileBandwidth = () =>
    live.get('/experiment/file_bandwidth').then(r => r.data as any);

// Live per-board / per-channel run statistics (rates) from caendaq
// Polled by several parts of a page at once: one answer serves them for a second.
export const getExperimentStats = () =>
    live.get('/experiment/stats', {}, { maxAgeMs: 1000 }).then(r => r.data as any);

// Reset the acquisition
/** `force`: the Force reset after a failed Stop, the only reset allowed during a run. */
export const reset = (force = false) =>
    api.post('/experiment/reset', force ? { force: true } : {}).then(res => res.data);

// Saves a register in the board's configuration (applied at the next run).
export const setSetting = (id: string, setting: string, value: string) =>
    api.post(`/digitizer/${id}/setting/${encodeURIComponent(setting)}`, { value: Number(value), online: false });

// ── Online tuning ───────────────────────────────────────────────────────────
// Saves the register to the board's configuration and, with `online`, writes it
// to the board as well so the change takes effect immediately. The save always
// happens; `written` says whether the board itself took it, and `reason`
// explains a refusal (a register that is not safe to move mid-acquisition, a
// disconnected board).
export type ApplySettingResult = {
    saved: boolean;
    written: boolean;
    reason: string;
    via: 'run' | 'probe' | '';
    address: string;
    value: string;
};

export const applySetting = (id: string, setting: string, value: number, online: boolean) =>
    api.post(`/digitizer/${id}/setting/${setting}`, { value, online })
        .then(res => res.data as ApplySettingResult);

// Registers this board allows to be changed while it is acquiring, as
// {"0x106C": "Trigger Threshold"}. Used to mark the fields before anything is sent.
export const getOnlineRegisters = (id: string) =>
    api.get(`/digitizer/${id}/online_registers`)
        .then(res => res.data as { dpp: string; registers: Record<string, string> });

export const getChannelEnabled = (id: string, channel: string) =>
    api.get(`/digitizer/channel/${id}/${channel}`).then(res => res.data);

export const setChannelEnabled = (id: string, channel: string, value: string) =>
    api.post(`/digitizer/channel/${id}/${channel}`, { value: Number(value) });

export const getBoardSettings = (id: string) =>
    api.get(`/digitizer/${id}/registers`).then(res => res.data);

export const getBoardConnectivity = () =>
    live.get('/digitizer/connectivity').then(r => r.data as any);

// ── Board discovery ─────────────────────────────────────────────────────────
// The server probes the links (as CoMPASS does) and reports what is plugged in.
// Scanning runs in the background because a full sweep is hundreds of probes:
// start it, then poll the status until it is no longer 'running'.
export type ScanOptions = {
    usb: { enabled: boolean; links: number };
    optical: { enabled: boolean; links: number; nodes: number };
    a4818: { enabled: boolean; pids: string[]; nodes: number };
    vme: { enabled: boolean; link_type: string; link_num: string; start: string; end: string; step: string };
};

export type DiscoveredBoard = {
    model: string;
    serial: string;
    channels: number;
    adc_bits: number;
    roc_firmware: string;
    amc_firmware: string;
    dpp: string | null;
    link_type: string;
    link_num: string;
    /** Its node on the optical chain (0 on USB and behind a VME bridge). */
    node?: number;
    /** A free WebDAQ id to suggest: not the node (two boards behind one bridge are both node 0). */
    id: number;
    vme: string;
    already_configured: boolean;
};

export type ScanStatus = {
    status: 'idle' | 'running' | 'done' | 'cancelled' | 'error';
    message: string;
    progress: { done: number; total: number };
    elapsed: number;
    eta: number | null;
    found: DiscoveredBoard[];
    errors: string[];
};

export const startBoardScan = (options: ScanOptions) =>
    api.post('/digitizer/scan', options).then(res => res.data as ScanStatus);

export const getBoardScanStatus = () =>
    api.get('/digitizer/scan').then(res => res.data as ScanStatus);

export const cancelBoardScan = () =>
    api.post('/digitizer/scan/cancel').then(res => res.data as ScanStatus);

// Board status monitoring
export const getBoardStatus = () =>
    live.get('/experiment/get_board_status').then(r => r.data as any);

// Refresh board connections
export const refreshBoardConnections = () =>
    api.post('/experiment/refresh_board_connections');

// ─── Board health ────────────────────────────────────────────────────────────
// Every readout counter caendaq keeps per board for the run. Counters are
// cumulative and reset at each run start; null means the installed caendaq build
// does not report that one.
export type BoardCounters = {
    buffers_read: number | null;
    bytes_read: number | null;
    bytes_written: number | null;
    blocks_dropped: number | null;
    comm_errors: number | null;
    events_decoded: number | null;
    /** Blocks the online decoder skipped while behind: missing from the spectra, present in the file. */
    decode_dropped?: number | null;
    /** Events without a time stamp or energy word (Board Configuration 0x8000 bits 18/19 off). */
    incomplete_events?: number | null;
    board_failures: number | null;
    failed: boolean;
    /** Only read errors for some seconds: the board or its link is gone. */
    not_answering?: boolean;
};

export type BoardDiagnostics = {
    running: boolean;
    boards: Record<string, BoardCounters>;
    fail_meaning: string;
};

export const getBoardDiagnostics = () =>
    api.get('/experiment/board_diagnostics').then(res => res.data as BoardDiagnostics);

/**
 * The registers behind a board's live spectra: during a run the ones it
 * started with ('run'), between runs the saved configuration ('saved').
 * Same register shape as getBoardSettings.
 */
export const getRunRegisters = (id: string) =>
    api.get(`/digitizer/${id}/run_registers`).then(res => res.data as {
        source: 'run' | 'saved'
        run: number | null
        registers: Record<string, { value_hex: string; value_dec: number; name: string; channel: number; address: string }>
        /** During a run, per channel, the energy-scale fields written to the board since it started. */
        scale_changed?: Record<string, string[]>
    });
