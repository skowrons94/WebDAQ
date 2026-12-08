import { formatDuration } from '@/lib/logbook'

/** "Stop run 4 (3 min 24 s)?": the length, not a clock time like "3:24". */
export const stopRunTitle = (runNumber: number | null, elapsed: number): string =>
  `${runNumber !== null ? `Stop run ${runNumber}` : 'Stop the run'}${elapsed > 0 ? ` (${formatDuration(elapsed)})` : ''}?`

/**
 * What a Stop does, said the same way on the dashboard and in the phone run
 * bar: whether the run is being written to disk.
 */
export function StopRunBody({ saving }: { saving: boolean | null }) {
  return (
    <>
      {saving === null ? (
        <p>Checking saving…</p>
      ) : saving ? (
        <p>Saving is <span className="font-semibold text-foreground">on</span>. The files are kept.</p>
      ) : (
        <p className="font-semibold text-destructive">
          Saving is off. Nothing from this run is on disk.
        </p>
      )}
    </>
  )
}
