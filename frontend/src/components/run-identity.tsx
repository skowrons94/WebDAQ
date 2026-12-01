'use client'

import { useState } from 'react'
import { Check, Copy, Pencil, X } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { InfoTooltip } from '@/components/ui/info-tooltip'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { setRunDoi, type RunDetail } from '@/lib/api'
import { RunCitation } from '@/components/export/run-export'

const ROW = 'flex items-baseline justify-between gap-4 py-1 border-b border-border/40 last:border-0'
const LABEL = 'text-xs text-muted-foreground shrink-0 inline-flex items-baseline gap-1.5'

/**
 * The two rows of a run's card that say what the run is called outside this
 * directory: its identifier (made by the server, only shown) and its DOI
 * (given by a repository, entered here once the run has been deposited).
 *
 * The rows look like the card's other rows (data-dashboard.tsx, Field).
 */
export function RunIdentity({ detail }: { detail: RunDetail }) {
  const { toast } = useToast()
  const { canOperate } = useAccount()
  // The run's page is not read again after a save: what was saved is kept here.
  const [doi, setDoi] = useState(detail.doi ?? '')
  const [draft, setDraft] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const identifier = detail.identifier ?? ''

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(identifier)
      toast({ title: 'Identifier copied', description: identifier })
    } catch {
      toast({ title: 'Could not copy', description: 'Select the identifier and copy it by hand.', variant: 'destructive' })
    }
  }

  const save = async () => {
    if (draft === null) return
    try {
      setSaving(true)
      await setRunDoi(detail.run_number, draft.trim())
      // As the server keeps it: without the address in front.
      setDoi(draft.trim().replace(/^(https?:\/\/(dx\.)?doi\.org\/|doi:\s*)/i, ''))
      setDraft(null)
      toast({ title: draft.trim() ? 'DOI recorded' : 'DOI removed', description: `Run ${detail.run_number}` })
    } catch (error) {
      const message = (error as { response?: { data?: { message?: string } } })?.response?.data?.message
      toast({ title: 'Not saved', description: message || 'The server did not accept the DOI.', variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <div className={ROW}>
        <span className={LABEL}>
          Identifier
          <span className="self-center">
            <InfoTooltip text="What this run is called outside this directory. It never changes, and is written into the run's metadata.json and ro-crate-metadata.json." />
          </span>
        </span>
        {identifier ? (
          <span className="flex min-w-0 items-center gap-1">
            <code className="min-w-0 break-all text-right text-xs">{identifier}</code>
            <Button variant="ghost" size="icon" className="-my-1 h-7 w-7 shrink-0" onClick={copy}
              aria-label="Copy the run identifier" title="Copy">
              <Copy className="h-3.5 w-3.5" />
            </Button>
          </span>
        ) : <span className="text-xs text-muted-foreground">—</span>}
      </div>
      <div className={ROW}>
        <span className={LABEL}>
          DOI
          <span className="self-center">
            <InfoTooltip text="Given by the repository the run was deposited in (Zenodo, for instance). WebDAQ records it; it does not make DOIs or publish anything." />
          </span>
        </span>
        {draft === null ? (
          <span className="flex min-w-0 items-center gap-1">
            {doi
              ? <a href={`https://doi.org/${doi}`} target="_blank" rel="noreferrer"
                  className="min-w-0 break-all text-right text-xs underline underline-offset-2">{doi}</a>
              : <span className="text-xs text-muted-foreground">—</span>}
            {canOperate && (
              <Button variant="ghost" size="icon" className="-my-1 h-7 w-7 shrink-0" onClick={() => setDraft(doi)}
                aria-label={doi ? 'Change the DOI of this run' : 'Record the DOI of this run'}
                title={doi ? 'Change' : 'Record a DOI'}>
                <Pencil className="h-3.5 w-3.5" />
              </Button>
            )}
          </span>
        ) : (
          <form className="flex min-w-0 flex-1 items-center justify-end gap-1"
            onSubmit={(e) => { e.preventDefault(); save() }}>
            <Input value={draft} onChange={(e) => setDraft(e.target.value)} autoFocus disabled={saving}
              aria-label="DOI of this run" placeholder="10.5281/zenodo.1234567"
              className="h-7 max-w-64 text-xs"
              onKeyDown={(e) => { if (e.key === 'Escape') setDraft(null) }} />
            <Button type="submit" variant="ghost" size="icon" className="h-7 w-7 shrink-0" disabled={saving}
              aria-label="Save the DOI" title="Save">
              <Check className="h-3.5 w-3.5" />
            </Button>
            <Button type="button" variant="ghost" size="icon" className="h-7 w-7 shrink-0" disabled={saving}
              onClick={() => setDraft(null)} aria-label="Cancel" title="Cancel">
              <X className="h-3.5 w-3.5" />
            </Button>
          </form>
        )}
      </div>
      <RunCitation detail={detail} doi={doi} />
    </>
  )
}
