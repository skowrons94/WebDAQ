import { formatDuration } from '@/lib/logbook'

/** "after 11 min 46 s": a length, not a clock time like "11:46". */
export const stopRunText = (elapsed: number): string =>
  `Acquisition ends for every board${elapsed > 0 ? ` after ${formatDuration(elapsed)}` : ''}.`

/**
 * What a Stop does, said the same way on the dashboard and in the phone run
 * bar: how long the run went, whether it is being written to disk, and that
 * starting again makes a new run.
 */
export function StopRunBody({ elapsed, saving }: { elapsed: number; saving: boolean | null }) {
  return (
    <>
      <p>{stopRunText(elapsed)}</p>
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
