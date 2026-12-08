// The experiment: its description, the experiments list, backups.
import { noteRestartAsked } from '@/store/server-link-store';
import type { CurrentExperiment, Experiment, ExperimentList } from '@/lib/experiments';
import api from './client';

// ── The experiment's description ─────────────────────────────────────────────
// Who took the data, under what licence they may be reused, and the identifier
// runs refer to (server/app/services/experiment_info.py; Settings → Experiment
// description).

export interface ExperimentCreator {
    name: string;
    /** ORCID iD, as 0000-0002-1825-0097. */
    orcid?: string;
    affiliation?: string;
    /** ROR id of the affiliation, as 05a28rw58. */
    ror?: string;
}

export interface LicenseOption { id: string; name: string; url: string; summary: string }

export interface ExperimentDescription {
    title: string;
    description: string;
    keywords: string[];
    creators: ExperimentCreator[];
    /** An SPDX identifier from `licenses`, a web address or a sentence; '' while none is chosen. */
    license: string;
    funding: string[];
    /** Of the experiment as a whole, once deposited somewhere that gives one. */
    doi: string;
    facility: string;
}

export interface ExperimentInfo extends ExperimentDescription {
    /** Made once by the server, never changed; null only where conf/ cannot be written. */
    identifier: string | null;
    /** The same as it is written into files: urn:uuid:… */
    identifier_uri: string | null;
    licenses: LicenseOption[];
}

export const getExperimentInfo = () =>
    api.get('/experiment/info').then(res => res.data as ExperimentInfo);

/** Change the fields given; the others, and the identifier, stay. */
export const setExperimentInfo = (change: Partial<ExperimentDescription>) =>
    api.put('/experiment/info', change).then(res => res.data as ExperimentInfo);

/** Make the running experiment's settings what a new experiment starts with. */
export const saveExperimentTemplate = () =>
    api.post('/site/template').then(res => res.data as { template: string[] });

export const clearExperimentTemplate = () =>
    api.delete('/site/template').then(res => res.data as { template: string[] });

// ── Experiments ──────────────────────────────────────────────────────────────
// The experiments this installation knows, and opening another one
// (server/app/services/experiments.py; Settings → Experiments, administrators).

export const listExperiments = () =>
    api.get('/experiments').then(res => res.data as ExperimentList);

/** Which experiment the server runs: also asked while waiting for it to come back in another. */
export const getCurrentExperiment = () =>
    api.get('/experiments/current', { timeout: 4000 }).then(res => res.data as CurrentExperiment);

export const createExperiment = (name: string) =>
    api.post('/experiments', { name }).then(res => res.data.experiment as Experiment);

export const addExistingExperiment = (directory: string) =>
    api.post('/experiments/existing', { directory }).then(res => res.data.experiment as Experiment);

/** Folders in the base folder that hold an experiment and are not on the list. */
export type FoundExperiment = { directory: string; name: string; title: string; runs: number; first_run: string | null; last_run: string | null }

export const discoverExperiments = () =>
    api.get('/experiments/discover').then(res => res.data as { base: string; found: FoundExperiment[]; partial: boolean; readable: boolean });

export const setExperimentsBase = (directory: string) =>
    api.put('/experiments/base', { directory }).then(res => res.data.base as string);

export const setExperimentArchived = (id: string, archived: boolean) =>
    api.patch(`/experiments/${id}`, { archived }).then(res => res.data.experiment as Experiment);

/** The server answers, then stops and starts again in that experiment. */
export const openExperiment = (id: string) =>
    api.post(`/experiments/${id}/open`).then(res => {
        // The server restarts in the other experiment: the pages say
        // "restarting", not "not answering", while it is between the two.
        noteRestartAsked();
        return res.data as { restarting: boolean; experiment: Experiment };
    });

// ── Backups ──────────────────────────────────────────────────────────────────
// Archives of the experiment's records — the run database, conf/, calib/ and
// the small files of each run, never raw data (server/app/services/backup.py;
// Settings → Backups, administrators).

export interface BackupInfo {
    name: string;
    kind: 'auto' | 'manual';
    /** ISO time, UTC. */
    created: string;
    size: number;
    /** false: the file is there but cannot be read as a backup. */
    readable: boolean;
    includes_credentials: boolean | null;
    /** The built-in store of rates and trends (metrics.db) is in it. */
    includes_trends?: boolean | null;
    webdaq_version: string | null;
    included: { database: boolean; conf: number; calib: number; runs: number; run_files: number } | null;
    /** Logbook attachments kept next to the archive (backups/attachments/), not in it: an automatic one. */
    attachments_outside?: number;
}

export interface BackupList {
    backups: BackupInfo[];
    /** Where the archives are, on the DAQ computer. */
    directory: string;
    experiment: string;
    keep_automatic: number;
    record_max_bytes: number;
    /** Whether an archive is made every day (conf/backup.json). */
    automatic: boolean;
    /** How large the trends (metrics.db) are now; null when there are none. */
    trends_bytes?: number | null;
}

/** Switch the daily archive of this experiment on or off. */
export const setAutomaticBackups = (automatic: boolean) =>
    api.put('/backups/settings', { automatic }).then(res => res.data as { automatic: boolean });

export const getBackups = () =>
    api.get('/backups').then(res => res.data as BackupList);

export const createBackup = (withCredentials = true, withTrends = false) =>
    api.post('/backups', { with_credentials: withCredentials, with_trends: withTrends })
        .then(res => res.data as { backup: BackupInfo });

export const downloadBackup = (name: string) =>
    api.get(`/backups/${encodeURIComponent(name)}`, { responseType: 'blob' }).then(res => res.data as Blob);

export const deleteBackup = (name: string) =>
    api.delete(`/backups/${encodeURIComponent(name)}`).then(res => res.data as { backups: BackupInfo[] });
