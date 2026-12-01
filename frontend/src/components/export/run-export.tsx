'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Copy, FolderOutput } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { InfoTooltip } from '@/components/ui/info-tooltip'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { getCitation, type RunDetail } from '@/lib/api'
import { depositStateLabel, repositoryName } from '@/lib/export'
import { ExportDialog } from './export-dialog'

/** "Export…" on a run's page: the dialog, for this one run. */
export function RunExportButton({ runNumber }: { runNumber: number }) {
  const { canOperate } = useAccount()
  const [open, setOpen] = useState(false)
  if (!canOperate) return null
  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        <FolderOutput className="mr-2 h-4 w-4" />
        Export…
      </Button>
      <ExportDialog open={open} onOpenChange={setOpen} selected={[runNumber]} />
    </>
  )
}

const ROW = 'flex items-baseline justify-between gap-4 py-1 border-b border-border/40 last:border-0'
const LABEL = 'text-xs text-muted-foreground shrink-0 inline-flex items-baseline gap-1.5'

/**
 * The rows of a run's card that say how to cite it and where it was
 * deposited. `doi` is the DOI as the card shows it now: after it is edited
 * there, the sentence is asked for again.
 */
export function RunCitation({ detail, doi }: { detail: RunDetail; doi: string }) {
  const { toast } = useToast()
  const [citation, setCitation] = useState(detail.citation ?? '')

  useEffect(() => {
    if ((detail.doi ?? '') === doi) { setCitation(detail.citation ?? ''); return }
    getCitation(detail.run_number).then((found) => setCitation(found.citation ?? '')).catch(() => { /* keeps the old one */ })
  }, [detail.run_number, detail.doi, detail.citation, doi])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(citation)
      toast({ title: 'Citation copied', description: citation })
    } catch {
      toast({ title: 'Could not copy', description: 'Select the text and copy it by hand.', variant: 'destructive' })
    }
  }

  // The newest deposit that is not yet what the DOI above says.
  const pending = (detail.deposits ?? []).find((d) => d.status !== 'published')
  const published = (detail.deposits ?? []).find((d) => d.status === 'published' && d.doi === doi)

  return (
    <>
      {citation && (
        <div className={ROW}>
          <span className={LABEL}>
            Cite this
            <span className="self-center">
              <InfoTooltip text={doi
                ? 'How to cite the deposited dataset this run is part of.'
                : 'This run has no DOI yet: the sentence ends with its permanent identifier. Once the run is deposited in a repository, cite the DOI instead.'} />
            </span>
          </span>
          <span className="flex min-w-0 items-start gap-1">
            <span className="min-w-0 break-words text-right text-xs">{citation}</span>
            <Button variant="ghost" size="icon" className="-my-1 h-7 w-7 shrink-0" onClick={copy}
              aria-label="Copy the citation" title="Copy the citation">
              <Copy className="h-3.5 w-3.5" />
            </Button>
          </span>
        </div>
      )}
      {(published || pending) && (
        <div className={ROW}>
          <span className={LABEL}>Deposited</span>
          <span className="min-w-0 text-right text-xs">
            {published && (
              <span className="block">
                {published.html_url
                  ? <a href={published.html_url} target="_blank" rel="noreferrer" className="underline underline-offset-2">{repositoryName(published.base_url)}</a>
                  : repositoryName(published.base_url)}
                {published.test ? ' (test repository: not a real DOI)' : ''}
              </span>
            )}
            {pending && (
              <span className="block text-muted-foreground">
                {depositStateLabel(pending.status)} on {repositoryName(pending.base_url)}, DOI {pending.doi} reserved.{' '}
                <Link href="/logbook?tab=exports" className="underline underline-offset-2">Exports</Link>
              </span>
            )}
          </span>
        </div>
      )}
    </>
  )
}
