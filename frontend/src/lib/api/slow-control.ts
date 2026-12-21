// Slow control.
import api from './client';

// ── Slow control (server/app/routes/slow_control.py) ─────────────────────────
// Gauges and pumps on serial ports: found, added, read and commanded.

export type SlowReadingStatus = 'ok' | 'off' | 'underrange' | 'overrange' | 'error' | 'no_sensor' | 'unknown' | 'moving';

export interface SlowReading {
    id: string;
    label: string;
    unit: string;
    kind: 'pressure' | 'speed' | 'temperature' | 'power' | 'state' | 'current' | 'hours' | string;
    value: number | string | null;
    status: SlowReadingStatus;
    text?: string;
    at?: number | string | null;
    graphite?: boolean;
    stats?: boolean;
    default_label?: string;
    words?: string[];
    /** What a rule may test on it: a word, a number, or nothing (a relay without end switches). */
    test?: 'word' | 'number' | null;
    /** The name it is stored under (Graphite, stats.csv, alert rules). */
    metric?: string;
}

export interface SlowActionParam { id: string; label: string; unit?: string; min?: number; max?: number }

export interface SlowAction {
    id: string;
    label: string;
    /** What the driver says about it ("the backing pump must be running"). */
    description?: string;
    confirm?: boolean;
    danger?: boolean;
    params?: SlowActionParam[];
    /** The reading it changes: its button is on that reading's row. */
    reading?: string;
}

export interface SlowDevice {
    id: string;
    label: string;
    driver: string;
    driver_label?: string;
    model?: string;
    kind: 'gauge' | 'pump' | string;
    port: string;
    address?: number | null;
    enabled: boolean;
    poll_s: number;
    connected?: boolean;
    last_ok?: number | string | null;
    error?: string | null;
    /** A chassis whose setup sends no commands (trips only announce). */
    read_only?: boolean;
    /** Commands a trip holds now, and why (server: protection.Guard.blocks). */
    held?: Record<string, string>;
    /** Outputs whose trip's danger is there now, with why: released at once when commands are allowed. */
    trips_now?: string[];
    /** busy: held by another computer (a cDAQ reserved elsewhere); released: given back here.
     *  Either is not tried again until Connect. */
    state: 'ok' | 'stale' | 'error' | 'off' | 'busy' | 'released' | string;
    readings: SlowReading[];
    actions: SlowAction[];
    /** What the device said when it was added: model, firmware, channels. */
    info?: { model?: string; firmware?: string; channels?: number; [key: string]: unknown };
    /** The last command sent: by whom, when (epoch s), and how it went. */
    last_action?: { action: string; label: string; by: string; at: number; ok: boolean; message?: string } | null;
}

export interface SlowDriver {
    key: string;
    label: string;
    kind: 'gauge' | 'pump' | string;
    description?: string;
    /** RS-485 or pump-number address, where the device has one. */
    address?: { default: number; min: number; max: number } | null;
    serial_defaults?: { baudrate?: number; [key: string]: unknown };
    readings_template?: { id: string; label: string; unit: string; kind: string }[];
    actions?: SlowAction[];
    /** Which manual the protocol comes from (or that it is still to be checked). */
    source?: string;
    /** 'serial', or 'daqmx' for an NI chassis. */
    link?: string;
    /** Named in a setup file (an NI chassis): not added from here. */
    configured?: boolean;
}

export interface SlowPort { port: string; description?: string; hwid?: string; in_use_by?: string | null; simulated?: boolean }

export interface SlowDiscovery {
    state: 'idle' | 'running' | 'done' | 'failed' | string;
    found: { port: string; driver: string; driver_label?: string; model?: string; channels?: number; address?: number | null }[];
    tried?: number;
    total?: number;
    message?: string;
}

export interface SlowDeviceSettings {
    label?: string;
    enabled?: boolean;
    poll_s?: number;
    readings?: Record<string, { label?: string; graphite?: boolean; stats?: boolean }>;
    /** A chassis's channels and interlocks (server: ni_cdaq.py), checked whole. */
    config?: ChassisConfig;
}

/** An NI chassis as its setup names it (doc/slow-control.md). Fields the page
 *  does not show (sim, min_a, …) are kept as they come. */
export interface ChassisOutput {
    id: string; label: string; line: string; on: string; off: string; invert: boolean;
    feedback: { on?: string; off?: string } | null; travel_s: number; cycle_s: number;
    /** Its state is its relay read back (end switches not wired): rules may test it. */
    by_relay?: boolean;
    danger: ('on' | 'off' | 'cycle')[]; [key: string]: unknown;
}
export interface ChassisInput { id: string; label: string; line: string; on: string; off: string; invert: boolean; show: boolean; [key: string]: unknown }
export interface ChassisCurrent {
    id: string; label: string; channel: string; unit: string; kind: string;
    scale: [number, number, number, number] | null; log: boolean; [key: string]: unknown;
}
export interface ChassisRtd { id: string; label: string; channel: string; rtd_type: string; wires: number; min_c: number; max_c: number; [key: string]: unknown }
export interface ChassisConfig {
    read_only: boolean; supply: string[]; outputs: ChassisOutput[]; inputs: ChassisInput[];
    currents: ChassisCurrent[]; rtds: ChassisRtd[];
    /** Left out when the channels are saved: the server keeps the stored ones. */
    requires?: SlowRule[]; protect?: SlowTripRule[];
    /** The chassis's own watchdog: 0 off; `watchdog_network`: also on a lost network. */
    watchdog_s: number; watchdog_network: boolean;
}

export const getSlowConfig = (id: string) =>
    api.get(`/slow_control/devices/${encodeURIComponent(id)}/config`).then(res => res.data.config as ChassisConfig);

export const getSlowDrivers = () =>
    api.get('/slow_control/drivers').then(res => res.data as SlowDriver[]);

export const getSlowPorts = (simulated = false) =>
    api.get('/slow_control/ports', { params: simulated ? { simulated: 1 } : {} }).then(res => res.data as SlowPort[]);

export const startSlowDiscovery = (body: { ports?: string[]; drivers?: string[] } = {}) =>
    api.post('/slow_control/discover', body).then(res => res.data as SlowDiscovery);

export const getSlowDiscovery = () =>
    api.get('/slow_control/discover').then(res => res.data as SlowDiscovery);

export const getSlowDevices = () =>
    api.get('/slow_control/devices').then(res => res.data as SlowDevice[]);

/** `force`: add it although nothing answered on the port (409 code "no_answer"). */
export const addSlowDevice = (body: { label: string; driver: string; port: string; address?: number | null; serial?: Record<string, unknown>; poll_s?: number; force?: boolean }) =>
    api.post('/slow_control/devices', body).then(res => res.data as SlowDevice);

export const updateSlowDevice = (id: string, body: SlowDeviceSettings) =>
    api.put(`/slow_control/devices/${encodeURIComponent(id)}`, body).then(res => res.data as SlowDevice);

/** The alert rules watching a device's readings: asked before removing it. */
export const getSlowDeviceRules = (id: string) =>
    api.get(`/slow_control/devices/${encodeURIComponent(id)}/rules`).then(res => (res.data?.rules ?? []) as string[]);

/** `force`: also when alert rules watch it (the server asks first: 409 used_by_rules). */
export const removeSlowDevice = (id: string, force = false) =>
    api.delete(`/slow_control/devices/${encodeURIComponent(id)}${force ? '?force=1' : ''}`).then(res => res.data);

/** `confirm`: the device's label as typed, which the server asks for a dangerous command. */
export const slowDeviceAction = (id: string, action: string, params?: Record<string, number>, confirm?: string) =>
    api.post(`/slow_control/devices/${encodeURIComponent(id)}/actions/${encodeURIComponent(action)}`,
             { ...(params ? { params } : {}), ...(confirm !== undefined ? { confirm } : {}) })
        .then(res => res.data as { ok: boolean; message?: string });

/** One more try at a device another computer held: never taking it from there. */
export const connectSlowDevice = (id: string) =>
    api.post(`/slow_control/devices/${encodeURIComponent(id)}/connect`).then(res => res.data as SlowDevice);

/** A chassis another computer holds, taken from it; `confirm` is the device's name. */
export const takeOverSlowDevice = (id: string, confirm: string) =>
    api.post(`/slow_control/devices/${encodeURIComponent(id)}/take_over`, { confirm }).then(res => res.data as SlowDevice);

/** A chassis given back for another computer to reserve; `confirm` is the device's name. */
export const releaseSlowDevice = (id: string, confirm: string) =>
    api.post(`/slow_control/devices/${encodeURIComponent(id)}/release`, { confirm }).then(res => res.data as SlowDevice);

/** A drawing of the setup (server: readers/slow_control/scheme.py), in its own units. */
export interface SlowSchemeItem {
    type: 'valve' | 'pump' | 'relay' | 'gauge' | 'value' | 'pipe' | 'text' | 'box';
    at?: [number, number];
    points?: [number, number][];
    width?: number;
    size?: number | [number, number];
    text?: string;
    label?: string;
    /** Live items: the device by its name and one of its readings. */
    device?: string;
    reading?: string;
    rotate?: 0 | 90 | 180 | 270;
}

export interface SlowScheme { size: [number, number]; background?: string; items: SlowSchemeItem[] }

export type SchemeItemType = SlowSchemeItem['type'];

/** Stored devices not loaded, and what an older stored setup had that is read otherwise now. */
export interface SlowLoadStatus { unloaded: { label: string; driver: string; port: string; why: string }[]; load_error: string | null; notes: string[] }

export const getSlowLoadStatus = () =>
    api.get('/slow_control/status').then(res => res.data as SlowLoadStatus);

/** A stored device that cannot load, taken out of the file (administrators). */
export const removeSlowUnloaded = (label: string) =>
    api.delete(`/slow_control/unloaded/${encodeURIComponent(label)}`).then(res => res.data);

export const getSlowScheme = () =>
    api.get('/slow_control/scheme').then(res => (res.data?.scheme ?? null) as SlowScheme | null);

/** A new drawing, or none (null); the server checks it. */
export const putSlowScheme = (scheme: SlowScheme | null) =>
    api.put('/slow_control/scheme', { scheme }).then(res => (res.data?.scheme ?? null) as SlowScheme | null);

/** One condition of an interlock (server: readers/slow_control/interlocks.py). */
export type SlowCondition =
    | { run: 'stopped' }
    | { device?: string; reading: string; is?: string; is_not?: string; below?: number; above?: number };

export interface SlowRule { action: string; when: SlowCondition[]; message?: string }

export interface SlowInterlocks {
    read_only: boolean;
    /** Every command, with its conditions and whether each holds now. */
    actions: {
        id: string; label: string; reading: string; target: string; allowed: boolean;
        conditions: { when: SlowCondition; message: string; text: string; ok: boolean; why: string | null; now: string }[];
    }[];
    requires: SlowRule[];
    /** Trips (server: protection.py): what closes by itself, and how each stands now. */
    protect: SlowTripRule[];
    trips: SlowTrip[];
    /** The commands a trip may send: each releases a relay. */
    safe_actions: { id: string; label: string }[];
}

export interface SlowTripRule { action: string; when: SlowCondition[]; lost_s: number; message?: string }

export interface SlowTrip {
    index: number; action: string; target: string; lost_s: number; message: string;
    /** `holds`: the danger is there now (true), not (false), or cannot be told (null). */
    conditions: { when: SlowCondition; text: string; holds: boolean | null; now: string }[];
    tripped: boolean; at: number | null; why: string | null; danger_now: string | null;
    sent: boolean | null; confirmed: boolean; failed: number | null;
    /** Its output is already in its released state. */
    released?: boolean;
}

export const putSlowProtect = (id: string, protect: SlowTripRule[]) =>
    api.put(`/slow_control/devices/${encodeURIComponent(id)}/protect`, { protect }).then(res => res.data as SlowInterlocks);

export const ackSlowTrip = (id: string, index: number, action: string) =>
    api.post(`/slow_control/devices/${encodeURIComponent(id)}/trips/${index}/ack`, { action }).then(res => res.data as SlowInterlocks);

export const getSlowInterlocks = (id: string) =>
    api.get(`/slow_control/devices/${encodeURIComponent(id)}/interlocks`).then(res => res.data as SlowInterlocks);

export const putSlowInterlocks = (id: string, requires: SlowRule[]) =>
    api.put(`/slow_control/devices/${encodeURIComponent(id)}/interlocks`, { requires }).then(res => res.data as SlowInterlocks);

/** Every numeric slow-control reading, by the name it is stored under: for stats.csv and alert rules. */
export interface SlowMetric { metric: string; device: string; device_label: string; reading: string; label: string; unit: string; kind: string; stored: boolean }

export const getSlowMetrics = () =>
    api.get('/slow_control/metrics').then(res => res.data as SlowMetric[]);

/** The devices as a setup file. */
export const getSlowSetup = () =>
    api.get('/slow_control/setup').then(res => res.data as { devices: unknown[] });

/** Add (or update, by name) the devices of a setup file; `simulated`: on simulated ports. */
export const loadSlowSetup = (setup: unknown, simulated = false) =>
    api.post('/slow_control/setup', setup, { params: simulated ? { simulated: 1 } : {} })
        .then(res => res.data as { added: string[]; updated: string[] });

/** The setup files on the DAQ computer: saved there, or examples of the installation. */
export interface StoredSetup { name: string; where: 'saved' | 'example' }

export const getStoredSetups = () =>
    api.get('/slow_control/setups').then(res => res.data as StoredSetup[]);

export const loadStoredSetup = (name: string, simulated = false) =>
    api.post(`/slow_control/setups/${encodeURIComponent(name)}/load`, null, { params: simulated ? { simulated: 1 } : {} })
        .then(res => res.data as { added: string[]; updated: string[] });

export const saveStoredSetup = (name: string) =>
    api.put(`/slow_control/setups/${encodeURIComponent(name)}`).then(res => res.data as { name: string });

export const getSlowHistory =(device: string, reading: string, minutes = 60) =>
    api.get('/slow_control/history', { params: { device, reading, minutes } }).then(res => res.data as { t: number; v: number }[]);
