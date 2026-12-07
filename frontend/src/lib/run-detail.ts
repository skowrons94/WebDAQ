/**
 * Words of the completed-run page (components/data-dashboard.tsx RunDetailView)
 * that depend on what the run's files hold: kept here, without React, so that
 * the tests can say what each state reads as.
 */

/** "1,234 samples" or "showing 2,000 of 51,200 samples". */
export function sampleText(total: number, shown: number, downsampled: boolean): string {
  const n = (v: number) => v.toLocaleString('en-US')
  const noun = total === 1 ? 'sample' : 'samples'
  return downsampled && shown < total ? `showing ${n(shown)} of ${n(total)} ${noun}` : `${n(total)} ${noun}`
}

/** What a run's Stats tab says when it has nothing to plot. */
export interface StatsAbsence { title: string; text: string }

/**
 * Why a run has no monitored metrics to show, told apart by what its files
 * say: no stats.csv at all (the run was not saved, or the recording did not
 * start), a stats.csv with no metric column (none was chosen for recording),
 * or metric columns with no sample written.
 */
export function statsAbsence(data: { available: boolean; columns: string[]; n_samples: number } | null): StatsAbsence {
  if (!data || !data.available) {
    return {
      title: 'No statistics recorded',
      text: 'The run was not saved, or recording did not start.',
    }
  }
  if (data.columns.length <= 1) {
    return {
      title: 'No metrics chosen',
      text: 'Choose metrics to record on the Monitored trends page.',
    }
  }
  return {
    title: 'No samples',
    text: `${data.columns.length - 1} metric${data.columns.length === 2 ? '' : 's'}, no value during the run.`,
  }
}

/**
 * The line under a board's register table: an empty snapshot is not "no
 * register matches" a filter nobody typed.
 */
export function registerNote(total: number, shown: number, filter: string): string | null {
  if (total === 0) return 'No register snapshot'
  if (shown === 0) return filter.trim() ? `No register matches "${filter.trim()}"` : 'No registers'
  return null
}

/** What the Convert tab says about the run's raw-data format. */
export function formatSupport(format: { format: string | null; analysable: boolean; reason: string | null } | undefined):
  { supported: boolean | null; text: string } {
  if (!format || format.format === null) return { supported: null, text: 'No raw data file' }
  const name = format.format === 'caendat' ? 'CAEN .caendat'
    : format.format === 'hdf5' ? 'SIS3316 HDF5'
    : format.format === 'listmode' ? 'Driver list-mode (.wdlm)'
    : format.format === 'mixed' ? '.caendat and HDF5' : format.format
  if (format.format === 'caendat') return { supported: true, text: `${name}.` }
  // Saved as coincidences only: RUReader (or WebDAQ itself) converts the coincidence file.
  if (format.format === 'coincidences') return { supported: true, text: 'Coincidence file (.wdqc).' }
  if (format.format === 'mixed') return { supported: true, text: `${name}. Only the .caendat files are converted.` }
  // A plug-in driver's run (the demo boards): WebDAQ converts its files itself.
  if (format.format === 'listmode') return { supported: true, text: `${name}.` }
  // The server's reason already names the format.
  return { supported: false, text: format.reason || `${name} cannot be converted. RUReader reads .caendat only.` }
}

/**
 * A start time as the run's file wrote it (local DAQ clock, no offset), to
 * the second: "2026-12-01 20:10:05.123456" → "2026-12-01 20:10:05". Shown as
 * written, not converted: the file says nothing of its time zone.
 */
export function toSeconds(recorded: string): string {
  return recorded.replace(/(\d{2}:\d{2}:\d{2})[.,]\d+/, '$1').trim()
}
